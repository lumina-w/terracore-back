"""Guards against committing local virtualenv symlinks.

`.gitignore` used to list `.venv/` with a trailing slash, which only matches
directories, so a `backend/.venv` symlink slipped into the repo pointing at
itself and broke `python -m venv .venv` in every fresh checkout.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or not (REPO_ROOT / ".git").exists(),
    reason="needs a git checkout (not available in the Docker build context)",
)


def _git(*args):
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )


def test_no_symlinks_are_tracked():
    tracked = _git("ls-files", "-s").stdout.splitlines()
    symlinks = [line.split("\t", 1)[1] for line in tracked if line.startswith("120000")]
    assert symlinks == []


@pytest.mark.parametrize("path", ["backend/.venv", ".venv", "backend/venv", "venv"])
def test_virtualenv_paths_are_ignored_even_as_symlinks(path):
    result = _git("check-ignore", "--no-index", "--quiet", path)
    assert result.returncode == 0, f"{path} is not ignored by .gitignore"
