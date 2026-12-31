"""Test that every run shows its model calls, tokens and cost, priced from the shipped table or the project's."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import pytest
from model_servers import FIXTURES, fake_server
from own_source import source_files
from test_first_run import dead, scored_repo, use_servers
from test_plan_guess_models import Logged

import codeseams.cli
import codeseams.model_commands.models_cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules import prices
from codeseams.model_rules.prices import Price, check_prices, price_for
from codeseams.model_rules.settings import SettingsError, load_settings
from codeseams.model_rules.usage import Counted, Usage, estimate_tokens
from codeseams.models import Usage as CallUsage

COMMAND_MODEL = json.dumps([sys.executable, str(FIXTURES / "fake_command_model.py"), "1000000"])
FIGURES = ("calls", "input_tokens", "output_tokens", "tokens_estimated", "cost_usd")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture as the working folder, with no local model server to find."""
    root = scored_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    use_servers(monkeypatch, dead(), dead())
    return root


class _Reporting(Logged):
    """The logging stub model, reporting 10 tokens in and 5 out for every call as a cloud provider would."""

    def complete(self, messages, **options: object) -> str:
        self.last_usage = CallUsage(10, 5)
        return super().complete(messages, **options)


@pytest.fixture
def stub(monkeypatch) -> list[tuple[str, str]]:
    """Build every model through the reporting stub and return the log of its calls."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: _Reporting(config, calls))
    monkeypatch.setattr(codeseams.model_commands.models_cli, "load_model", lambda config: _Reporting(config, calls))
    return calls


def _json(arguments: list[str], capsys) -> dict:
    code = run(arguments)
    captured = capsys.readouterr()
    assert code is ExitCode.CLEAN, captured.err
    return json.loads(captured.out)


def _text(arguments: list[str], capsys) -> str:
    code = run(arguments)
    captured = capsys.readouterr()
    assert code is ExitCode.CLEAN, captured.err
    return captured.out


def _ollama_table(url: str, extra: str = "") -> str:
    return f'[tool.seams.model]\nprovider = "ollama"\nbase_url = "{url}"\nmodel = "gemma3:4b"\n{extra}'


OVERRIDE = '\n[tool.seams.prices."ollama/gemma3:4b"]\ninput_per_mtok = 2.0\noutput_per_mtok = 4.0\n'


# Criterion 1. Terminal and JSON show calls, tokens and cost for score, plan, apply and seams models test.


@pytest.mark.parametrize("arguments", [["score", "--format", "json", "--seed", "1"], ["plan", "--json", "--seed", "1"],
                                       ["models", "test", "--format", "json"]])
def test_every_model_command_reports_the_four_usage_fields_in_json(repo, stub, capsys, arguments) -> None:
    (repo / "pyproject.toml").write_text(_ollama_table(dead(), OVERRIDE))
    usage = _json(arguments, capsys)["usage"]
    calls = len(stub)
    assert calls > 0 and set(usage) == set(FIGURES)
    # The stub reports 10 tokens in and 5 out for every call, priced at $2 and $4 per million.
    assert usage == {"calls": calls, "input_tokens": 10 * calls, "output_tokens": 5 * calls,
                     "tokens_estimated": False, "cost_usd": round(calls * (10 * 2.0 + 5 * 4.0) / 1e6, 6)}


@pytest.mark.parametrize("arguments", [["score", "--seed", "1"], ["plan", "--seed", "1"], ["models", "test"]])
def test_every_model_command_says_the_same_figures_in_the_terminal(repo, stub, capsys, arguments) -> None:
    (repo / "pyproject.toml").write_text(_ollama_table(dead(), OVERRIDE))
    out = _text(arguments, capsys)
    calls = len(stub)
    cost = f"${calls * 40 / 1e6:,.4f}"
    said = (f"Model calls: {calls:,}. Tokens: {10 * calls:,} in, {5 * calls:,} out. Cost: {cost}."
            if arguments[0] == "models" else
            f"This run made {calls:,} model calls, {10 * calls:,} tokens in and {5 * calls:,} out, cost {cost}.")
    assert said in out.splitlines(), out


def test_each_step_carries_its_own_usage_and_the_total_adds_them_up(repo, capsys) -> None:
    with fake_server("ollama", ["gemma3:4b"]) as ollama:
        (repo / "pyproject.toml").write_text(_ollama_table(ollama.url, OVERRIDE))
        report = _json(["score", "--format", "json", "--seed", "1"], capsys)
    steps = [entry["usage"] for entry in report["models"]]
    assert [entry["step"] for entry in report["models"]] == ["plan", "guess"]
    for field in ("calls", "input_tokens", "output_tokens"):
        assert sum(step[field] for step in steps) == report["usage"][field]
    assert math.isclose(sum(step["cost_usd"] for step in steps), report["usage"]["cost_usd"], abs_tol=1e-6)


# Criterion 2. A run with no model calls shows 0 calls, 0 tokens and 0 cost.

ZERO = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "tokens_estimated": False, "cost_usd": 0.0}


def test_score_with_no_model_shows_zero_usage_in_json_and_terminal(repo, capsys) -> None:
    assert _json(["score", "--format", "json"], capsys)["usage"] == ZERO
    assert "Model calls: 0. Tokens: 0. Cost: 0." in _text(["score"], capsys).splitlines()


def test_plan_with_no_model_shows_zero_usage_in_json_and_terminal(repo, capsys) -> None:
    assert _json(["plan", "--json"], capsys)["usage"] == ZERO
    out = _text(["plan", "--force"], capsys)
    assert "This run made 0 model calls, 0 tokens in and 0 out, cost 0." in out.splitlines()


def test_zero_usage_says_zero_in_plain_words() -> None:
    assert Usage().as_json() == ZERO
    assert Usage().line() == "Model calls: 0. Tokens: 0. Cost: 0."
    assert Usage().words() == "0 model calls, 0 tokens in and 0 out, cost 0"


# Criterion 3. A shipped price table, overridable in config. Provider tokens where given, else a marked estimate.


def test_the_shipped_table_prices_a_known_cloud_model_by_its_exact_id(repo, capsys, monkeypatch) -> None:
    monkeypatch.setenv("SEAMS_TEST_CLOUD_KEY", "test-value")
    with fake_server("anthropic") as cloud:
        (repo / "pyproject.toml").write_text(
            f'[tool.seams.model]\nprovider = "anthropic"\nbase_url = "{cloud.url}"\nmodel = "claude-haiku-4-5"\n'
            'api_key_env = "SEAMS_TEST_CLOUD_KEY"\n')
        usage = _json(["models", "test", "--format", "json"], capsys)["usage"]
    calls = len(cloud.prompts)
    assert prices.SHIPPED["claude-haiku-4-5"] == (1.0, 5.0)
    assert usage["cost_usd"] == round(calls * (10 * 1.0 + 5 * 5.0) / 1e6, 6) and usage["tokens_estimated"] is False


def test_the_project_price_wins_over_the_shipped_one() -> None:
    config = {"provider": "openai_compatible", "model": "gpt-4o-mini"}
    assert price_for(config) == Price(0.15, 0.6)
    assert price_for(config, {"gpt-4o-mini": {"input_per_mtok": 1, "output_per_mtok": 2}}) == Price(1.0, 2.0)
    by_provider = {"openai_compatible/gpt-4o-mini": {"input_per_mtok": 3, "output_per_mtok": 4},
                   "gpt-4o-mini": {"input_per_mtok": 1, "output_per_mtok": 2}}
    assert price_for(config, by_provider) == Price(3.0, 4.0)


def test_the_shipped_table_never_prices_a_local_model_that_shares_a_cloud_name() -> None:
    assert price_for({"provider": "ollama", "model": "gpt-4o"}) is None
    assert price_for({"provider": "command", "argv": ["x"]}) is None
    assert price_for({"provider": "ollama", "model": "gpt-4o"}, {"gpt-4o": {"input_per_mtok": 0,
                                                                             "output_per_mtok": 0}}) == Price(0, 0)


def test_seams_toml_spells_the_price_table_without_the_tool_prefix(tmp_path: Path) -> None:
    (tmp_path / "seams.toml").write_text('[prices."gemma3:4b"]\ninput_per_mtok = 0.5\noutput_per_mtok = 1\n')
    settings = load_settings(tmp_path)
    assert price_for({"provider": "ollama", "model": "gemma3:4b"}, settings.get("prices")) == Price(0.5, 1.0)


@pytest.mark.parametrize(("table", "words"), [
    ('[tool.seams.prices."m"]\ninput_per_mtok = -1\noutput_per_mtok = 1\n', '[tool.seams.prices."m"] input_per_mtok'),
    ('[tool.seams.prices."m"]\ninput_per_mtok = "cheap"\noutput_per_mtok = 1\n',
     '[tool.seams.prices."m"] input_per_mtok'),
    ('[tool.seams.prices."m"]\ninput_per_mtok = 1\n', '[tool.seams.prices."m"] output_per_mtok'),
    ('[tool.seams.prices."m"]\ninput_per_mtok = 1\noutput_per_mtok = 1\ncurrency = "EUR"\n', "currency"),
    ('[tool.seams]\nprices = 3\n', "[tool.seams.prices] must be a table"),
])
def test_a_broken_price_stops_with_exit_2_naming_the_key(repo, capsys, table, words) -> None:
    (repo / "pyproject.toml").write_text(table)
    with pytest.raises(SettingsError, match=re.escape(words)):
        load_settings(repo)
    assert run(["score"]) is ExitCode.TOOL_ERROR
    assert capsys.readouterr().err.startswith("Settings error:")


def test_check_prices_takes_whole_and_decimal_numbers_and_zero() -> None:
    check_prices({"a": {"input_per_mtok": 0, "output_per_mtok": 1.5}}, "tool.seams.prices")
    with pytest.raises(ValueError, match="must be a table"):
        check_prices({"a": 1}, "tool.seams.prices")


def test_a_model_that_reports_no_tokens_gets_a_local_estimate_marked_estimated(repo, capsys) -> None:
    (repo / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "command"\nargv = {COMMAND_MODEL}\n')
    usage = _json(["score", "--format", "json", "--seed", "1"], capsys)["usage"]
    assert usage["calls"] > 0 and usage["input_tokens"] > 0 and usage["output_tokens"] > 0
    assert usage["tokens_estimated"] is True and usage["cost_usd"] is None
    out = _text(["score", "--seed", "1", "--new-questions"], capsys)  # asks again, not today's saved guesses
    assert re.search(r"^This run made [\d,]+ model calls, [\d,]+ tokens in and [\d,]+ out \(estimated\), cost "
                     r"unpriced\.$", out, re.MULTILINE), out


class _Reports:
    """A fake model that reports the token counts it is given, or none."""

    name = "fake"

    def __init__(self, reported: CallUsage) -> None:
        self.last_usage, self._reported = CallUsage(), reported

    def complete(self, messages, **_: object) -> str:
        self.last_usage = self._reported
        return "abcdefghi"  # 9 characters, estimated as 3 tokens


def test_the_estimate_is_characters_over_four_rounded_up_and_only_fills_what_is_missing() -> None:
    assert (estimate_tokens(""), estimate_tokens("abcd"), estimate_tokens("abcde")) == (0, 1, 2)
    prompt = [{"role": "user", "content": "x" * 41}]  # 11 tokens
    reported = Counted(_Reports(CallUsage(100, 7)), Usage(), Price(1, 1))
    reported.complete(prompt)
    assert (reported.usage.input_tokens, reported.usage.output_tokens, reported.usage.estimated_calls) == (100, 7, 0)
    half = Counted(_Reports(CallUsage(100, None)), Usage())
    half.complete(prompt)
    assert (half.usage.input_tokens, half.usage.output_tokens, half.usage.as_json()["tokens_estimated"]) == (
        100, 3, True)
    none = Counted(_Reports(CallUsage()), Usage())
    none.complete(prompt)
    assert (none.usage.input_tokens, none.usage.output_tokens) == (11, 3)


class _Fails:
    name, last_usage = "fails", CallUsage()

    def complete(self, messages, **_: object) -> str:
        raise RuntimeError("down")


def test_a_failed_call_counts_as_a_call_with_no_tokens() -> None:
    counted = Counted(_Fails(), Usage(), Price(1, 1))
    with pytest.raises(RuntimeError):
        counted.complete([{"role": "user", "content": "hello"}])
    assert counted.usage.as_json() == {**ZERO, "calls": 1}


# Criterion 4. A model with no known price shows unpriced in the terminal and null in JSON.


def test_a_local_model_with_no_price_is_unpriced_in_the_terminal_and_null_in_json(repo, capsys) -> None:
    with fake_server("ollama", ["gemma3:4b"]) as ollama:
        (repo / "pyproject.toml").write_text(_ollama_table(ollama.url))
        usage = _json(["models", "test", "--format", "json"], capsys)["usage"]
        out = _text(["models", "test"], capsys)
    assert usage["calls"] > 0 and usage["cost_usd"] is None and usage["tokens_estimated"] is False
    assert re.search(r"^Model calls: [\d,]+\. Tokens: [\d,]+ in, [\d,]+ out\. Cost: unpriced\.$", out, re.MULTILINE)


def test_a_run_with_one_priced_and_one_unpriced_model_is_unpriced_in_total(repo, capsys) -> None:
    with fake_server("ollama", ["gemma3:4b", "qwen3:8b"]) as ollama:
        (repo / "pyproject.toml").write_text(
            _ollama_table(ollama.url, OVERRIDE.replace("gemma3:4b", "qwen3:8b"))
            + '\n[tool.seams.model.guess]\nmodel = "qwen3:8b"\n')
        report = _json(["score", "--format", "json", "--seed", "1"], capsys)
    steps = {entry["step"]: entry["usage"] for entry in report["models"]}
    assert steps["plan"]["cost_usd"] is None and steps["guess"]["cost_usd"] > 0
    assert report["usage"]["cost_usd"] is None


def test_a_usage_record_read_back_says_the_same_words() -> None:
    for record in ({**ZERO, "calls": 3, "input_tokens": 30, "output_tokens": 15, "cost_usd": 0.0123},
                   {**ZERO, "calls": 3, "input_tokens": 30, "output_tokens": 15, "cost_usd": None,
                    "tokens_estimated": True}):
        again = Usage.from_json(record)
        assert again.as_json() == record
    assert Usage.from_json({**ZERO, "calls": 2, "cost_usd": 0.01234}).line().endswith("Cost: $0.0123.")


# Criterion 5. Usage figures stay in the terminal and the JSON and are never sent anywhere.


def test_no_model_request_carries_the_usage_figures(repo, capsys) -> None:
    with fake_server("ollama", ["gemma3:4b"]) as ollama:
        (repo / "pyproject.toml").write_text(_ollama_table(ollama.url, OVERRIDE))
        first = _json(["score", "--format", "json", "--seed", "1"], capsys)["usage"]
        _json(["score", "--format", "json", "--seed", "1"], capsys)
        _json(["models", "test", "--format", "json"], capsys)
    # Every request went to the one configured address, and none of them holds a usage word or the first totals.
    assert ollama.prompts and all(seen.startswith(("POST /api/chat", "GET /api/tags")) for seen in ollama.seen)
    for prompt in ollama.prompts:
        assert not re.search(r"cost_usd|input_tokens|output_tokens|tokens_estimated|Model calls|unpriced", prompt)
        assert f"{first['input_tokens']} tokens" not in prompt


def test_no_code_that_speaks_to_a_model_reads_the_usage_or_the_prices() -> None:
    providers = [path for path in source_files() if path.parent.name == "models"]
    assert providers
    for path in providers:
        text = path.read_text(encoding="utf-8")
        assert "codeseams.model_rules.usage" not in text and "codeseams.model_rules.prices" not in text, path.name


def test_the_mcp_find_code_result_carries_the_same_usage_object(repo, stub, monkeypatch, capsys) -> None:
    from test_score_outputs_name_model import _serve

    (repo / "pyproject.toml").write_text(_ollama_table(dead(), OVERRIDE))
    found = _serve(monkeypatch, capsys, [("find_code", {"question": "Where is the price of an order worked out?"})])
    usage = found[2]["result"]["structuredContent"]["usage"]
    calls = len(stub)
    assert calls > 0 and usage == {"calls": calls, "input_tokens": 10 * calls, "output_tokens": 5 * calls,
                                   "tokens_estimated": False, "cost_usd": round(calls * 40 / 1e6, 6)}
