"""deploy.sh and deploy-stg.sh deploy the backend image by digest, pulled from GHCR.

CD builds and pushes the application image (web, scheduler, celery, celery-beat) and
passes its digest to the script on the VPS. The scripts pull it, never build it, and they
record it in the env file (BACK_IMAGE_TAG / BACK_IMAGE_TAG_STG) only once the migration
went through, so a failed deploy leaves the env file naming the image that is serving.

The scripts run for real against stubs of docker, git, curl and sleep that log their
calls. The docker stub also copies the env file at the moments that matter.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
FRONT = "sha256:" + "f" * 64
SHA = "c" * 40

STACKS = {
    "stg": {
        "script": "deploy-stg.sh",
        "env_file": ".env.stg",
        "var": "BACK_IMAGE_TAG_STG",
        "path_var": "TERRACORE_STG_REPO_PATH",
        "web": "terracore-stg-web",
        "base_env": f"DB_NAME=terracore_stg\nFRONT_IMAGE_TAG_STG={FRONT}\n",
    },
    "prod": {
        "script": "deploy.sh",
        "env_file": ".env",
        "var": "BACK_IMAGE_TAG",
        "path_var": "TERRACORE_REPO_PATH",
        "web": "terracore-web",
        "base_env": f"DB_NAME=terracore\nFRONT_IMAGE_TAG={FRONT}\n",
    },
}

# STACK_EXISTS=1 makes the bare `docker inspect <web>` succeed (redeploy path); otherwise
# it fails and the first-deploy path runs. FAIL_ON makes any docker call whose arguments
# contain that text fail. Every call logs its arguments and the value of the image
# variable it sees in its environment.
DOCKER_STUB = """#!/bin/bash
echo "$*" >> "$CALLS"
echo "$*|${!VARNAME:-<unset>}" >> "$CALLS.docker"
if [ "$1" = "inspect" ]; then
  case "$*" in
    *com.docker.compose.project*) echo terracore-prod; exit 0 ;;
    *--format*) echo healthy; exit 0 ;;
    *) [ "$STACK_EXISTS" = "1" ] && exit 0 || exit 1 ;;
  esac
fi
if [ -n "$FAIL_ON" ]; then
  case "$*" in *"$FAIL_ON"*) exit 1 ;; esac
fi
case "$*" in
  *migrate*) cp "$ENVFILE" "$CALLS.at-migrate" ;;
  *"up -d --no-deps web"*) cp "$ENVFILE" "$CALLS.at-up" ;;
esac
exit 0
"""

LOGGING_STUB = '#!/bin/bash\necho "git $*" >> "$CALLS"\nexit 0\n'


@pytest.fixture(params=["stg", "prod"])
def stack(request, tmp_path):
    cfg = STACKS[request.param]
    (tmp_path / "backend").mkdir()
    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "backup-pg.sh").write_text('#!/bin/bash\necho "backup" >> "$CALLS"\n')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "docker": DOCKER_STUB,
        "git": LOGGING_STUB,
        "curl": '#!/bin/bash\n[ "$CURL_FAIL" = "1" ] && exit 1\nexit 0\n',
        "sleep": "#!/bin/bash\nexit 0\n",
    }
    for name, body in stubs.items():
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)
    return {**cfg, "repo": tmp_path, "env_path": tmp_path / "backend" / cfg["env_file"]}


def write_env(stack, extra=""):
    stack["env_path"].write_text(stack["base_env"] + extra)


def run(stack, *args, stack_exists=True, fail_on="", curl_fail=False, **env):
    repo = stack["repo"]
    calls = repo / "calls.log"
    base_env = {k: v for k, v in os.environ.items() if k != "DEPLOY_SHA"}
    full_env = {
        **base_env,
        "PATH": f"{repo / 'bin'}:{os.environ['PATH']}",
        stack["path_var"]: str(repo),
        "CALLS": str(calls),
        "VARNAME": stack["var"],
        "ENVFILE": str(stack["env_path"]),
        "STACK_EXISTS": "1" if stack_exists else "0",
        "FAIL_ON": fail_on,
        "CURL_FAIL": "1" if curl_fail else "0",
        **env,
    }
    result = subprocess.run(
        ["bash", str(ROOT / stack["script"]), *args],
        env=full_env,
        capture_output=True,
        text=True,
    )
    lines = calls.read_text().splitlines() if calls.exists() else []
    docker_log = Path(f"{calls}.docker")
    seen = (
        [line.rsplit("|", 1) for line in docker_log.read_text().splitlines()]
        if docker_log.exists()
        else []
    )
    compose_env = [value for args_line, value in seen if args_line.startswith("compose")]
    return result, lines, compose_env


def compose_calls(lines):
    return [line for line in lines if line.startswith("compose")]


def recorded(stack):
    for line in stack["env_path"].read_text().splitlines():
        if line.startswith(stack["var"] + "="):
            return line.split("=", 1)[1]
    return None


def test_first_deploy_records_the_digest_it_was_given(stack):
    write_env(stack)

    result, lines, _ = run(stack, NEW, stack_exists=False)

    assert result.returncode == 0, result.stderr
    assert recorded(stack) == NEW
    calls = compose_calls(lines)
    assert any(" pull " in f" {c} " and " web " in f" {c} " for c in calls)
    assert not any(" build " in f" {c} " and " web " in f" {c} " for c in calls)


def test_without_an_argument_it_redeploys_the_digest_recorded_in_the_env_file(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, compose_env = run(stack)

    assert result.returncode == 0, result.stderr
    assert recorded(stack) == OLD
    assert compose_env
    assert set(compose_env) == {OLD}


@pytest.mark.parametrize(
    "arg", ["sha256:" + "0" * 64, "sha256:abc", "sha256:" + "G" * 64, "sha256:" + "a" * 63]
)
def test_unusable_digest_fails_before_touching_docker(stack, arg):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, arg)

    assert result.returncode == 1
    assert "No usable image digest" in result.stderr
    assert compose_calls(lines) == []
    assert recorded(stack) == OLD


def test_no_digest_anywhere_fails_before_touching_docker(stack):
    write_env(stack)

    result, lines, _ = run(stack)

    assert result.returncode == 1
    assert "No usable image digest" in result.stderr
    assert compose_calls(lines) == []


def test_unknown_argument_is_refused(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, "latest")

    assert result.returncode == 1
    assert "Unknown argument" in result.stderr
    assert compose_calls(lines) == []


def test_malformed_deploy_sha_fails_before_touching_docker(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW, DEPLOY_SHA="not-a-sha")

    assert result.returncode == 1
    assert "DEPLOY_SHA" in result.stderr
    assert compose_calls(lines) == []


def test_deploy_sha_pins_the_checkout(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW, DEPLOY_SHA=SHA)

    assert result.returncode == 0, result.stderr
    assert f"git reset --hard {SHA}" in lines


def test_checkout_follows_the_branch_without_deploy_sha(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW)

    assert result.returncode == 0, result.stderr
    branch = "origin/stg" if stack["script"] == "deploy-stg.sh" else "origin/main"
    assert f"git reset --hard {branch}" in lines


def test_redeploy_pulls_the_image_and_never_builds_it(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW)

    assert result.returncode == 0, result.stderr
    calls = compose_calls(lines)
    pull = next(i for i, c in enumerate(calls) if " pull " in f" {c} ")
    up_web = next(i for i, c in enumerate(calls) if "up -d --no-deps web" in c)
    assert pull < up_web
    assert "web scheduler celery celery-beat nginx" in calls[pull]
    # nginx is the official image pinned by digest: nothing is built on the host.
    assert not any(" build " in f" {c} " or "--build" in c for c in calls), calls
    up_nginx = next(i for i, c in enumerate(calls) if "up -d --no-deps nginx" in c)
    reload = next(i for i, c in enumerate(calls) if "nginx -s reload" in c)
    assert up_web < up_nginx < reload


def test_every_compose_call_sees_the_new_digest(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, compose_env = run(stack, NEW)

    assert result.returncode == 0, result.stderr
    assert compose_env
    assert set(compose_env) == {NEW}


def test_env_file_keeps_the_old_digest_until_the_migration_went_through(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, _, _ = run(stack, NEW)

    assert result.returncode == 0, result.stderr
    calls = stack["repo"] / "calls.log"
    at_migrate = Path(f"{calls}.at-migrate").read_text()
    at_up = Path(f"{calls}.at-up").read_text()
    assert f"{stack['var']}={OLD}" in at_migrate
    assert f"{stack['var']}={NEW}" in at_up
    assert recorded(stack) == NEW


def test_failed_migration_keeps_the_old_digest_and_does_not_recreate_the_app(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW, fail_on="migrate")

    assert result.returncode != 0
    assert recorded(stack) == OLD
    assert not any("up -d --no-deps web" in c for c in compose_calls(lines))


def test_failed_pull_touches_nothing(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, lines, _ = run(stack, NEW, fail_on=" pull ")

    assert result.returncode != 0
    assert recorded(stack) == OLD
    calls = compose_calls(lines)
    assert not any(" up " in f" {c} " or " run " in f" {c} " for c in calls)
    assert "backup" not in lines


def fail_health_check():
    # stg checks with curl on the host; prod with wget inside the nginx container.
    return {"curl_fail": True, "fail_on": "wget"}


def test_failed_health_check_prints_the_rollback_command(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, _, _ = run(stack, NEW, **fail_health_check())

    assert result.returncode == 1
    assert f"{stack['script']} {OLD}" in result.stderr


def test_no_rollback_hint_when_redeploying_the_same_digest(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")

    result, _, _ = run(stack, OLD, **fail_health_check())

    assert result.returncode == 1
    assert "Rollback" not in result.stderr


def test_variable_is_appended_on_its_own_line_when_the_file_has_no_trailing_newline(stack):
    stack["env_path"].write_text(stack["base_env"].rstrip("\n"))

    result, _, _ = run(stack, NEW, stack_exists=False)

    assert result.returncode == 0, result.stderr
    lines = stack["env_path"].read_text().splitlines()
    assert f"{stack['var']}={NEW}" in lines
    assert any(line.startswith("DB_NAME=") for line in lines)


def test_env_file_is_rewritten_in_place(stack):
    write_env(stack, f"{stack['var']}={OLD}\n")
    before = stack["env_path"].stat().st_ino

    result, _, _ = run(stack, NEW)

    assert result.returncode == 0, result.stderr
    assert stack["env_path"].stat().st_ino == before
    assert recorded(stack) == NEW
