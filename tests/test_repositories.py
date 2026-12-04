import subprocess as sp
from pathlib import Path
from typing import Optional

import pytest

from oth.libraries.repositories import create_repository, get_type_of_repository
from oth.libraries.repositories.base import BaseRepository
from oth.libraries.repositories.git import (
    GitCloneStatus,
    GitRepository,
    IncorrectGitRepositoryOriginError,
    InvalidGitTransferProtocolError,
)

# ---------------------------------------------------------------------------
# Test BaseRepository
# ---------------------------------------------------------------------------


def test_instantiate_base_repository():
    with pytest.raises(TypeError):
        BaseRepository("pytest")

    class BadDummyRepository(BaseRepository):
        pass

    with pytest.raises(TypeError):
        BadDummyRepository("pytest")

    class GoodDummyRepository(BaseRepository):
        @classmethod
        def get_application_parent_directory_from_env(cls) -> str:
            return "apd"

        @classmethod
        def get_repository_branch_from_env(cls) -> Optional[str]:
            return "rb"

        def _build_repository_url_from_env(self) -> str:
            return "url"

        def clone(self, destination: Path) -> None:
            pass

    with pytest.raises(TypeError):
        GoodDummyRepository()

    gd = GoodDummyRepository("pytest")
    assert gd.application == "pytest"
    assert gd.url == "url"
    assert gd.branch == "rb"


# ---------------------------------------------------------------------------
# Test GitRepository
# ---------------------------------------------------------------------------


def test_get_application_parent_directory_from_env(make_config):
    with pytest.raises(ValueError):
        GitRepository.get_application_parent_directory_from_env()

    make_config({"OTHCTL_GIT_APP_PARENT_DIR": "somewhere/tests"})
    assert (
        GitRepository.get_application_parent_directory_from_env() == "somewhere/tests"
    )


def test_get_repository_branch_from_env(make_config):
    assert GitRepository.get_repository_branch_from_env() is None

    make_config({"OTHCTL_GIT_REPS_BRANCH": "pytest"})
    assert GitRepository.get_repository_branch_from_env() == "pytest"


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A local git repository with two branches, usable as a clone URL."""
    path = tmp_path / "origin" / "app.git"
    path.mkdir(parents=True)

    def git(*args: str) -> None:
        sp.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=path,
            check=True,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        )

    git("init", "-b", "main")
    (path / "README.md").write_text("main\n")
    git("add", ".")
    git("commit", "-m", "init")
    git("checkout", "-b", "feature")
    (path / "FEATURE").write_text("feature\n")
    git("add", ".")
    git("commit", "-m", "feature")
    git("checkout", "main")
    return path


def test_git_check_for_existing_clone(origin, tmp_path):
    gr = GitRepository("app", url=str(origin))

    assert gr._check_for_existing_clone(tmp_path / "empty") == GitCloneStatus.NOT_CLONED

    clone = tmp_path / "clone"
    sp.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    assert (
        gr._check_for_existing_clone(clone) == GitCloneStatus.CLONED_WITH_CORRECT_ORIGIN
    )

    gr.url = "https://example.invalid/other.git"
    assert (
        gr._check_for_existing_clone(clone)
        == GitCloneStatus.CLONED_WITH_INCORRECT_ORIGIN
    )


def test_build_repository_url_from_env(make_config):
    base = {
        "OTHCTL_GIT_MACHINE_NAME": "machine",
        "OTHCTL_GIT_APP_PARENT_DIR": "somewhere/tests",
        "OTHCTL_GIT_SSH_SERVER_URL": "git@github.com",
        "OTHCTL_GIT_HTTPS_SERVER_URL": "https://github.com",
    }

    make_config({**base, "OTHCTL_GIT_DATA_TRANSFER_PROTOCOL": "ssh"})
    assert (
        GitRepository("pytest")._build_repository_url_from_env()
        == "git@github.com:somewhere/tests/machine/pytest.git"
    )

    make_config({**base, "OTHCTL_GIT_DATA_TRANSFER_PROTOCOL": "https"})
    assert (
        GitRepository("pytest")._build_repository_url_from_env()
        == "https://github.com/somewhere/tests/machine/pytest.git"
    )

    make_config({**base, "OTHCTL_GIT_DATA_TRANSFER_PROTOCOL": "proto"})
    with pytest.raises(InvalidGitTransferProtocolError):
        GitRepository("pytest")


def test_clone(origin, tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    gr = GitRepository("app", url=str(origin))

    gr.clone(dest)
    assert (dest / "app" / "README.md").exists()
    assert not (dest / "app" / "FEATURE").exists()

    # cloning again into the same place is a no-op
    gr.clone(dest)

    gr.url = "https://example.invalid/app.git"
    with pytest.raises(IncorrectGitRepositoryOriginError):
        gr.clone(dest)


def test_clone_branch(origin, tmp_path):
    GitRepository("app", url=str(origin), branch="feature").clone(tmp_path)
    assert (tmp_path / "app" / "FEATURE").exists()


def test_branch_comes_from_config(make_config, origin):
    make_config({"OTHCTL_GIT_REPS_BRANCH": "feature"})
    assert GitRepository("app", url=str(origin)).branch == "feature"
    assert GitRepository("app", url=str(origin), branch="main").branch == "main"


# ---------------------------------------------------------------------------
# Test repositories module
# ---------------------------------------------------------------------------


def test_create_repository():
    with pytest.raises(TypeError, match="not supported"):
        create_repository("error", "pytest")

    repo = create_repository("git", "pytest", url="url", branch="branch")
    assert isinstance(repo, GitRepository)
    assert repo.application == "pytest"
    assert repo.url == "url"
    assert repo.branch == "branch"


def test_get_type_of_repository(make_config):
    assert get_type_of_repository() == "git"

    make_config({"OTHCTL_TYPE_OF_REPOSITORY": "other"})
    assert get_type_of_repository() == "other"
