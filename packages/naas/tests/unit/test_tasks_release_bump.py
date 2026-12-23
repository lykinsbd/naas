"""Unit tests for release-bump helpers in tasks.py.

The task itself does git/file/network side effects so we don't unit-test
the whole task body — those are exercised via `inv release-bump --dry-run`
during real release work. This file covers the pure validators that
catch operator mistakes before any side effects happen.
"""

import sys
from pathlib import Path

import pytest

# tasks.py lives at packages/naas/tasks.py, the same level as the naas/
# package. Add packages/naas/ to sys.path so the import works in any
# pytest collection mode.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from invoke import MockContext, Result
from tasks import (
    HELM_CHART,
    K8S_API_DEPLOYMENT,
    K8S_WORKER_DEPLOYMENT,
    PYPI_PACKAGES,
    RELEASE_BRANCH_RE,
    RELEASE_VERSION_RE,
    REPO_ROOT,
    _is_final_release,
    _read_pyproject_version,
    _validate_package_version,
    _validate_target_version,
    _write_pyproject_version,
    release_bump,
    release_package,
)


class TestReleaseBranchRegex:
    """Branch must match release/X.Y exactly — not finalize-X.Y.Z, not X.Y.Z."""

    @pytest.mark.parametrize(
        "branch",
        [
            "release/1.0",
            "release/1.3",
            "release/2.1",
            "release/10.5",
            "release/100.200",
        ],
    )
    def test_valid_release_branches(self, branch):
        assert RELEASE_BRANCH_RE.match(branch) is not None

    @pytest.mark.parametrize(
        "branch",
        [
            "release/finalize-2.1.0",  # historical leftover branch shape
            "release/1.0.0",  # patch level on the branch name not allowed
            "release/foo",
            "release/v1.3",
            "develop",
            "main",
            "feature/something",
            "hotfix/123",
            "",
        ],
    )
    def test_invalid_branches(self, branch):
        assert RELEASE_BRANCH_RE.match(branch) is None


class TestReleaseVersionRegex:
    """Version must be X.Y.Z, X.Y.ZbN, or X.Y.ZrcN. Alphas rejected."""

    @pytest.mark.parametrize(
        "version",
        [
            "1.3.0",
            "1.3.1",
            "1.3.0b1",
            "1.3.0b10",
            "1.3.0rc1",
            "1.3.0rc99",
            "10.20.30",
            "0.0.0",
        ],
    )
    def test_valid_versions(self, version):
        assert RELEASE_VERSION_RE.match(version) is not None

    @pytest.mark.parametrize(
        "version",
        [
            "1.3.0a1",  # alphas rejected: develop-only
            "1.3",
            "v1.3.0",
            "1.3.0-rc.1",  # SemVer style not supported
            "1.3.0.post1",
            "1.3.0.dev1",
            "garbage",
            "",
            "1.3.0b",  # number required after b
            "1.3.0rc",
        ],
    )
    def test_invalid_versions(self, version):
        assert RELEASE_VERSION_RE.match(version) is None


class TestIsFinalRelease:
    @pytest.mark.parametrize(
        "version, expected",
        [
            ("1.3.0", True),
            ("1.3.1", True),
            ("10.20.30", True),
            ("1.3.0b1", False),
            ("1.3.0rc1", False),
            ("1.3.0rc99", False),
        ],
    )
    def test(self, version, expected):
        assert _is_final_release(version) is expected


class TestValidateTargetVersion:
    """Branch + current + target compatibility checks."""

    @pytest.mark.parametrize(
        "current, target",
        [
            ("1.3.0a1", "1.3.0b1"),
            ("1.3.0b1", "1.3.0rc1"),
            ("1.3.0rc1", "1.3.0rc2"),
            ("1.3.0rc2", "1.3.0"),
            ("1.3.0", "1.3.1"),
            ("1.3.5", "1.3.6"),
            ("1.3.0", "1.3.10"),  # double-digit patch
        ],
    )
    def test_valid_progressions_on_release_1_3(self, current, target):
        # Should not raise
        _validate_target_version(current, target, "release/1.3")

    def test_target_major_minor_must_match_branch(self):
        with pytest.raises(SystemExit, match="does not match branch"):
            _validate_target_version("1.3.0a1", "1.4.0b1", "release/1.3")

    def test_target_must_be_strictly_greater(self):
        with pytest.raises(SystemExit, match="must be strictly greater"):
            _validate_target_version("1.3.0", "1.3.0", "release/1.3")

    def test_target_must_not_be_lower(self):
        # Lower version on a 1.3.x branch would be caught either by
        # major.minor mismatch or strictly-greater.
        with pytest.raises(SystemExit):
            _validate_target_version("1.3.5", "1.3.4", "release/1.3")

    def test_alpha_target_rejected(self):
        with pytest.raises(SystemExit, match="not a valid release version"):
            _validate_target_version("1.3.0", "1.3.0a1", "release/1.3")

    def test_garbage_target_rejected(self):
        with pytest.raises(SystemExit, match="not a valid release version"):
            _validate_target_version("1.3.0", "garbage", "release/1.3")

    def test_non_release_branch_rejected(self):
        with pytest.raises(SystemExit, match="not a release branch"):
            _validate_target_version("1.3.0", "1.3.1", "main")

    def test_finalize_branch_rejected(self):
        with pytest.raises(SystemExit, match="not a release branch"):
            _validate_target_version("1.3.0", "1.3.1", "release/finalize-2.1.0")


class TestK8sManifestPaths:
    """K8s manifest path constants must be absolute.

    The release-bump task runs `sed -i ... <path>` on these manifests via
    invoke's `c.run`, which executes in the current working directory.
    The documented invocation is `cd packages/naas && uv run invoke
    release-bump VERSION`, so a relative path would resolve against
    packages/naas/ and fail. See #494.
    """

    def test_k8s_api_deployment_is_absolute(self):
        assert K8S_API_DEPLOYMENT.is_absolute(), (
            "K8S_API_DEPLOYMENT must be absolute so the sed step works regardless of cwd. See #494."
        )

    def test_k8s_worker_deployment_is_absolute(self):
        assert K8S_WORKER_DEPLOYMENT.is_absolute(), (
            "K8S_WORKER_DEPLOYMENT must be absolute so the sed step works regardless of cwd. See #494."
        )

    def test_k8s_paths_anchored_at_repo_root(self):
        """Sanity: the manifests live where we expect under the repo root."""
        assert K8S_API_DEPLOYMENT == REPO_ROOT / "k8s" / "api" / "deployment.yaml"
        assert K8S_WORKER_DEPLOYMENT == REPO_ROOT / "k8s" / "worker" / "deployment.yaml"

    def test_helm_chart_is_absolute_and_exists(self):
        assert HELM_CHART.is_absolute()
        assert HELM_CHART == REPO_ROOT / "charts" / "naas" / "Chart.yaml"
        assert "\nappVersion:" in HELM_CHART.read_text()


def _git_context(branch="release/2.3", dirty="", behind="0"):
    """MockContext answering the git queries the release tasks make."""
    return MockContext(
        run={
            f"git -C {REPO_ROOT} rev-parse --abbrev-ref HEAD": Result(branch + "\n"),
            f"git -C {REPO_ROOT} status --porcelain": Result(dirty),
            f"git -C {REPO_ROOT} fetch origin": Result(""),
            f"git -C {REPO_ROOT} rev-list --count HEAD..origin/{branch}": Result(behind + "\n"),
        }
    )


@pytest.fixture
def pinned_versions(monkeypatch):
    """Pin current versions and fragments so dry-run tests do not depend on the working tree.

    On a release branch towncrier has already consumed every fragment, so a final-release
    dry-run would otherwise abort with "no changelog fragments".
    """
    import tasks

    monkeypatch.setattr(tasks, "_list_fragment_files", lambda: [Path("1.feature.md")])
    monkeypatch.setattr(tasks, "_read_pyproject_version", lambda path=None: "2.3.0rc1" if path is None else "1.0.0a1")


@pytest.mark.usefixtures("pinned_versions")
class TestReleaseBumpChartPin:
    """Final releases pin Chart.yaml appVersion; prereleases leave it alone."""

    def test_final_release_pins_chart_and_stages_it(self, capsys):
        release_bump(_git_context(), "2.3.0", dry_run=True, no_push=True)
        err = capsys.readouterr().err
        assert 'appVersion: "2.3.0"' in err
        assert "charts/naas/Chart.yaml" in err

    def test_prerelease_does_not_touch_chart(self, capsys):
        release_bump(_git_context(), "2.3.0rc9", dry_run=True, no_push=True)
        assert "Chart.yaml" not in capsys.readouterr().err


class TestPypiPackages:
    def test_tag_prefixes_match_publish_workflow(self):
        workflow = (REPO_ROOT / ".github" / "workflows" / "publish-pypi.yml").read_text()
        for info in PYPI_PACKAGES.values():
            assert f"'{info['tag_prefix']}*'" in workflow
            assert info["pypi_name"] in workflow

    def test_names_match_pyproject(self):
        import tomllib

        for info in PYPI_PACKAGES.values():
            with info["pyproject"].open("rb") as fh:
                assert tomllib.load(fh)["project"]["name"] == info["pypi_name"]


class TestValidatePackageVersion:
    @pytest.mark.parametrize("current, target", [("1.0.0a1", "1.0.0a2"), ("1.0.0a1", "1.0.0"), ("0.1.0a1", "0.1.0")])
    def test_valid(self, current, target):
        _validate_package_version(current, target)

    @pytest.mark.parametrize("target", ["1.0.0a1", "0.9.0"])
    def test_not_greater_rejected(self, target):
        with pytest.raises(SystemExit, match="strictly greater"):
            _validate_package_version("1.0.0a1", target)

    def test_garbage_rejected(self):
        with pytest.raises(SystemExit, match="Could not parse"):
            _validate_package_version("1.0.0a1", "banana")


class TestPyprojectVersionPath:
    def test_roundtrip_on_explicit_path(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nname = "x"\nversion = "1.0.0a1"\n')
        _write_pyproject_version("1.0.0a2", pyproject)
        assert _read_pyproject_version(pyproject) == "1.0.0a2"


@pytest.mark.usefixtures("pinned_versions")
class TestReleasePackage:
    def test_dry_run_client(self, capsys):
        release_package(_git_context(), "client", "1.0.0a2", dry_run=True, no_push=True)
        err = capsys.readouterr().err
        assert "chore(release): naas-api-client 1.0.0a2" in err
        assert "client-v1.0.0a2" in err
        assert "packages/naas-client/pyproject.toml" in err

    def test_dry_run_mcp_pushes_atomically(self, capsys):
        release_package(_git_context(), "mcp", "1.0.0a2", dry_run=True)
        err = capsys.readouterr().err
        assert "chore(release): mcp-server-naas 1.0.0a2" in err
        assert "push --atomic origin release/2.3 mcp-v1.0.0a2" in err

    def test_dry_run_does_not_edit_pyproject(self):
        before = PYPI_PACKAGES["client"]["pyproject"].read_text()
        release_package(_git_context(), "client", "1.0.0a2", dry_run=True, no_push=True)
        assert PYPI_PACKAGES["client"]["pyproject"].read_text() == before

    def test_unknown_package_rejected(self):
        with pytest.raises(SystemExit, match="Unknown package"):
            release_package(_git_context(), "server", "1.0.0", dry_run=True)

    def test_non_release_branch_rejected(self):
        with pytest.raises(SystemExit, match="release/X.Y"):
            release_package(_git_context(branch="develop"), "client", "1.0.0a2", dry_run=True)

    def test_dirty_tree_rejected(self):
        with pytest.raises(SystemExit, match="dirty"):
            release_package(_git_context(dirty=" M x\n"), "client", "1.0.0a2", dry_run=True)

    def test_behind_remote_rejected(self):
        with pytest.raises(SystemExit, match="behind"):
            release_package(_git_context(behind="2"), "client", "1.0.0a2", dry_run=True)

    def test_older_version_rejected(self):
        with pytest.raises(SystemExit, match="strictly greater"):
            release_package(_git_context(), "client", "1.0.0a1", dry_run=True)
