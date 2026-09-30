import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy-stg.sh"

# docker exits non-zero for the bare `inspect terracore-stg-web` (no stack yet,
# so the first-deploy path runs) and reports healthy when asked for a status.
DOCKER_STUB = """#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$1" = "inspect" ]; then
  [ "$2" = "--format" ] && { echo healthy; exit 0; }
  exit 1
fi
exit 0
"""


@pytest.fixture
def stg_repo(tmp_path):
    (tmp_path / "backend").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "docker": DOCKER_STUB,
        "git": "#!/bin/bash\nexit 0\n",
        "curl": "#!/bin/bash\nexit 0\n",
        "sleep": "#!/bin/bash\nexit 0\n",
    }.items():
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)
    return tmp_path


def run_deploy(repo):
    calls = repo / "calls.log"
    env = {
        **os.environ,
        "PATH": f"{repo / 'bin'}:{os.environ['PATH']}",
        "TERRACORE_STG_REPO_PATH": str(repo),
        "CALLS": str(calls),
    }
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    lines = calls.read_text().splitlines() if calls.exists() else []
    return result, [line for line in lines if line.startswith("compose")]


def test_every_compose_call_interpolates_from_env_stg(stg_repo):
    (stg_repo / "backend" / ".env.stg").write_text(
        "DB_NAME=terracore_stg\nFRONT_IMAGE_TAG_STG=sha256:abc\n"
        f"BACK_IMAGE_TAG_STG=sha256:{'a' * 64}\n"
    )

    result, compose_calls = run_deploy(stg_repo)

    assert result.returncode == 0, result.stderr
    assert compose_calls
    env_file = stg_repo / "backend" / ".env.stg"
    for call in compose_calls:
        assert call.startswith(f"compose --env-file {env_file} -f "), call


def test_missing_env_stg_fails_before_touching_docker(stg_repo):
    result, compose_calls = run_deploy(stg_repo)

    assert result.returncode == 1
    assert ".env.stg not found" in result.stderr
    assert compose_calls == []


def test_empty_front_image_tag_fails_before_touching_docker(stg_repo):
    (stg_repo / "backend" / ".env.stg").write_text("DB_NAME=terracore_stg\nFRONT_IMAGE_TAG_STG=\n")

    result, compose_calls = run_deploy(stg_repo)

    assert result.returncode == 1
    assert "FRONT_IMAGE_TAG_STG is empty" in result.stderr
    assert compose_calls == []
