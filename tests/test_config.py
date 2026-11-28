"""Settings come from the environment and are validated once, at startup.

A wrong value must stop the program before it touches any document (fail
fast), naming the variable, instead of surfacing later as odd behaviour.
"""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from doc_intake.core.config import Settings


@pytest.fixture(autouse=True)
def isolated(no_doc_intake_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run each test in an empty directory with no DOC_INTAKE_ variable set.

    A developer's real .env or shell must not change a test's outcome. The
    blanked credentials (conftest.no_real_credentials) are removed too, after moving
    to a directory with no .env, so the defaults themselves are tested.
    """
    monkeypatch.chdir(tmp_path)
    for name in [name for name in os.environ if name.startswith("DOC_INTAKE_")]:
        monkeypatch.delenv(name)
    return tmp_path


def test_defaults_when_nothing_is_configured() -> None:
    assert Settings().log_level == "INFO"


def test_value_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOC_INTAKE_LOG_LEVEL", "DEBUG")
    assert Settings().log_level == "DEBUG"


def test_value_is_read_from_dotenv(isolated: Path) -> None:
    (isolated / ".env").write_text("DOC_INTAKE_LOG_LEVEL=WARNING\n", encoding="utf-8")
    assert Settings().log_level == "WARNING"


def test_environment_wins_over_dotenv(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (isolated / ".env").write_text("DOC_INTAKE_LOG_LEVEL=WARNING\n", encoding="utf-8")
    monkeypatch.setenv("DOC_INTAKE_LOG_LEVEL", "ERROR")
    assert Settings().log_level == "ERROR"


def test_invalid_value_fails_naming_the_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOC_INTAKE_LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError, match="log_level"):
        Settings()


def test_tessdata_dir_defaults_to_the_project_cache() -> None:
    assert Settings().tessdata_dir == Path(".cache/tessdata")


def test_tessdata_dir_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOC_INTAKE_TESSDATA_DIR", "/opt/tessdata")
    assert Settings().tessdata_dir == Path("/opt/tessdata")


def test_extraction_defaults() -> None:
    settings = Settings()
    assert settings.provider == "claude"
    assert settings.max_retries == 2
    assert settings.anthropic_api_key is None
    assert settings.openai_api_key is None


def test_auto_acceptance_is_off_unless_a_policy_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Off by default: every image-read value goes to review (D14, D22).
    assert Settings().acceptance_policy is None
    monkeypatch.setenv("DOC_INTAKE_ACCEPTANCE_POLICY", "/srv/doc-intake/policy.json")
    assert Settings().acceptance_policy == Path("/srv/doc-intake/policy.json")


def test_recordings_dir_defaults_to_the_project_cache() -> None:
    assert Settings().recordings_dir == Path(".cache/recordings")


@pytest.mark.parametrize(
    ("provider", "model"), [("claude", "claude-opus-5-5"), ("openai", "gpt-6.2-astra")]
)
def test_model_is_the_selected_provider_s(
    monkeypatch: pytest.MonkeyPatch, provider: str, model: str
) -> None:
    monkeypatch.setenv("DOC_INTAKE_PROVIDER", provider)
    assert Settings().model == model


def test_negative_retries_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOC_INTAKE_MAX_RETRIES", "-1")
    with pytest.raises(ValidationError, match="max_retries"):
        Settings()


def test_unknown_provider_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOC_INTAKE_PROVIDER", "gemini")
    with pytest.raises(ValidationError, match="provider"):
        Settings()


def test_api_key_is_hidden_from_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    # A key printed in a traceback or log line is a leaked key.
    monkeypatch.setenv("DOC_INTAKE_ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    settings = Settings()
    assert "sk-test-not-a-real-key" not in repr(settings)
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "sk-test-not-a-real-key"


def test_sam_api_key_is_read_and_hidden_from_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SAM.gov key only fetches the solicitation golden set (#70); a key in
    # .env that Settings did not know would stop every command (extra="forbid").
    monkeypatch.setenv("DOC_INTAKE_SAM_API_KEY", "sam-test-not-a-real-key")
    settings = Settings()
    assert "sam-test-not-a-real-key" not in repr(settings)
    assert settings.sam_api_key is not None
    assert settings.sam_api_key.get_secret_value() == "sam-test-not-a-real-key"


def test_anthropic_profile_defaults_to_none() -> None:
    assert Settings().anthropic_profile is None


def test_blank_anthropic_profile_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # conftest blanks it to hide a developer's .env, the same way as the keys.
    monkeypatch.setenv("DOC_INTAKE_ANTHROPIC_PROFILE", "  ")
    assert Settings().anthropic_profile is None


def test_anthropic_key_and_profile_together_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two Anthropic credentials is ambiguous: refuse to guess which one a run uses.
    monkeypatch.setenv("DOC_INTAKE_ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setenv("DOC_INTAKE_ANTHROPIC_PROFILE", "default")
    with pytest.raises(
        ValidationError, match=r"DOC_INTAKE_ANTHROPIC_API_KEY.*DOC_INTAKE_ANTHROPIC_PROFILE"
    ):
        Settings()


def test_rejected_settings_do_not_echo_the_key() -> None:
    # A validation error prints its input, and the input holds the raw key.
    # Pydantic shortens a long input but keeps both ends, so only the field
    # order would be hiding the key: a field declared after it would expose it.
    with pytest.raises(ValidationError) as error:
        Settings.model_validate(
            {"anthropic_api_key": "sk-test-not-a-real-key", "anthropic_profile": "p"}
        )
    assert "real-key" not in str(error.value)
