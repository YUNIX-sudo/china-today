"""Admin config-validation tests — the guard that stops a bad browser edit
from reaching the running pipeline. No DB / server needed.
"""

import pytest

pytest.importorskip("fastapi")

from china_today.admin.app import _CONFIG_FILES, _config_entry, _validate  # noqa: E402
from china_today.config import FiltersConfig, LLMConfig  # noqa: E402
from fastapi import HTTPException  # noqa: E402


def test_valid_filters_yaml_passes():
    good = "blacklist: [реклама]\nwhitelist: [пекин]\nmin_words: 5\nmin_words_with_media: 0\n"
    assert _validate(FiltersConfig, good) is None


def test_bad_yaml_syntax_rejected():
    err = _validate(FiltersConfig, "blacklist: [unclosed\n")
    assert err and "parse error" in err.lower()


def test_wrong_type_rejected_by_schema():
    err = _validate(LLMConfig, "n_threads: not_a_number\n")
    assert err and "schema error" in err.lower()


def test_non_mapping_rejected():
    err = _validate(FiltersConfig, "- just\n- a\n- list\n")
    assert err and "mapping" in err.lower()


def test_config_entry_lookup_and_404():
    for name in _CONFIG_FILES:
        filename, schema = _config_entry(name)
        assert filename.endswith(".yaml")
    with pytest.raises(HTTPException):
        _config_entry("nope")
