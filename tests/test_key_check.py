import pytest

from codeseams.model_rules.model_keys import _SECRET_VALUE


@pytest.mark.parametrize("value", ["task-model-1b", "/data/disk-images/answers.json", "risk-assessor-model"])
def test_ordinary_names_are_not_taken_for_keys(value):
    assert not _SECRET_VALUE.search(value)


@pytest.mark.parametrize("value", ["sk-abcdefgh12345678", "ghp_abcdefgh12345678", "xai-abcdefgh1234", "Bearer abcdefgh1234"])
def test_key_shaped_values_are_refused(value):
    assert _SECRET_VALUE.search(value)
