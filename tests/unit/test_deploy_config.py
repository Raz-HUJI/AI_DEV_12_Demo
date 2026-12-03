"""Static checks for Railway deployment packaging (offline, no Docker required)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SECRET_PATTERNS = (".env", ".streamlit/secrets.toml", "outputs/")


def _lines(name: str) -> list[str]:
    text = (ROOT / name).read_text(encoding="utf-8")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def _dockerfile() -> str:
    return (ROOT / "Dockerfile").read_text(encoding="utf-8")


def _instructions(keyword: str) -> list[str]:
    return [ln.strip() for ln in _dockerfile().splitlines()
            if ln.strip().upper().startswith(keyword + " ")]


# ----------------------------------------------------------------------------- railway.json


def test_railway_json_is_valid_and_uses_streamlit_healthcheck():
    cfg = json.loads((ROOT / "railway.json").read_text(encoding="utf-8"))
    assert cfg["build"]["builder"] == "DOCKERFILE"
    assert cfg["deploy"]["healthcheckPath"] == "/_stcore/health"
    assert cfg["deploy"]["healthcheckTimeout"] == 100
    assert cfg["deploy"]["restartPolicyType"] == "ON_FAILURE"


# ----------------------------------------------------------------------------- ignore files


@pytest.mark.parametrize("ignore_file", [".gitignore", ".dockerignore"])
@pytest.mark.parametrize("pattern", SECRET_PATTERNS)
def test_ignore_files_exclude_secrets_and_outputs(ignore_file, pattern):
    assert pattern in _lines(ignore_file)


def test_gitignore_keeps_env_example_tracked():
    assert "!.env.example" in _lines(".gitignore")


def test_dockerignore_excludes_local_only_content():
    lines = _lines(".dockerignore")
    for pattern in (".git", ".env.*", ".venv/", "__pycache__/", ".pytest_cache/", "tests/", "data/"):
        assert pattern in lines
    # README.md is the package's declared readme, so it must stay in the build context.
    assert "!README.md" in lines


# ----------------------------------------------------------------------------- Dockerfile


def test_dockerfile_base_image_and_install():
    assert _instructions("FROM") == ["FROM python:3.11-slim"]
    assert any("pip install --no-cache-dir ." in r for r in _instructions("RUN"))


def test_dockerfile_runs_as_non_root_user():
    users = _instructions("USER")
    assert users, "Dockerfile must switch to a non-root USER"
    assert users[-1].split()[1] not in ("root", "0")
    # USER must come before CMD so the app never runs as root.
    text = _dockerfile()
    assert text.rindex("\nUSER ") < text.index("\nCMD ")


def test_dockerfile_cmd_binds_all_interfaces_and_expands_port():
    cmds = _instructions("CMD")
    assert len(cmds) == 1
    cmd = cmds[0]
    assert not cmd.startswith("CMD ["), "use shell form so $PORT expands at runtime"
    assert "streamlit run src/deal_prep/ui/app.py" in cmd
    assert "--server.address=0.0.0.0" in cmd
    assert re.search(r"--server\.port=\$\{PORT:-8501\}", cmd)
    assert "--server.headless=true" in cmd


def test_dockerfile_never_bakes_secrets():
    text = _dockerfile()
    for name in ("SUPABASE_SECRET_KEY", "OPENAI_API_KEY", "TAVILY_API_KEY",
                 "SUPABASE_PUBLISHABLE_KEY", "APP_ACCESS_KEY", "secrets.toml"):
        assert name not in text
    assert not re.search(r"^\s*COPY\s+\.env", text, flags=re.MULTILINE)
    assert not re.search(r"^\s*COPY\s+\.\s", text, flags=re.MULTILINE), "copy only what is needed"


# ----------------------------------------------------------------------------- Streamlit config


def test_streamlit_config_has_safe_production_defaults():
    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert cfg["server"]["headless"] is True
    assert cfg["server"]["enableXsrfProtection"] is True
    assert cfg["browser"]["gatherUsageStats"] is False
    assert cfg["client"]["showErrorDetails"] == "none"


# ----------------------------------------------------------------------------- README


def test_readme_separates_railway_vars_from_admin_secret_key():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "streamlit run src/deal_prep/ui/app.py" in readme
    assert "Railway" in readme and "/_stcore/health" in readme
    railway = readme.split("### Railway Web Service Variables", 1)[1].split("###", 1)[0]
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY", "SUPABASE_URL",
                 "SUPABASE_PUBLISHABLE_KEY", "APP_ACCESS_KEY"):
        assert f"`{name}`" in railway
    assert "do NOT add `SUPABASE_SECRET_KEY`" in railway
    admin = readme.split("### Local Admin Ingest Variables", 1)[1]
    assert "`SUPABASE_SECRET_KEY`" in admin
