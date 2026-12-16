import pytest

from app.git_service import GitError, get_head_label, list_branches, resolve_repo_root

T0 = 1_700_000_000


def by_name(repo):
    return {branch.name: branch for branch in list_branches(str(repo))}


def test_repo_without_commits_has_no_branches(repo, git):
    assert list_branches(str(repo)) == []
    assert get_head_label(str(repo)) == "main"


def test_lists_branches_with_details(repo, git):
    git("commit", "--allow-empty", "-m", "first", at=T0)
    git("branch", "feature/ñ-one", at=T0 + 100)
    git("checkout", "feature/ñ-one", at=T0 + 100)
    git("commit", "--allow-empty", "-m", "subject | with ü\n\nbody", at=T0 + 200)

    branches = by_name(repo)

    assert set(branches) == {"main", "feature/ñ-one"}
    feature = branches["feature/ñ-one"]
    assert feature.is_current and not branches["main"].is_current
    assert (feature.created_at, feature.created_is_exact) == (T0 + 100, True)
    assert feature.updated_at == T0 + 200
    assert feature.subject == "subject | with ü"
    assert feature.author == "Ada Tester"
    assert git("rev-parse", "HEAD").startswith(feature.commit)
    assert get_head_label(str(repo)) == "feature/ñ-one"


def test_created_is_inexact_when_oldest_reflog_entries_expired(repo, git):
    git("commit", "--allow-empty", "-m", "first", at=T0)
    git("commit", "--allow-empty", "-m", "second", at=T0 + 500)
    log = repo / ".git" / "logs" / "refs" / "heads" / "main"
    log.write_text(log.read_text().splitlines(keepends=True)[1])

    main = by_name(repo)["main"]

    assert (main.created_at, main.created_is_exact) == (T0 + 500, False)


@pytest.mark.parametrize("content", [None, "", "garbage\n"])
def test_created_is_unknown_without_usable_reflog(repo, git, content):
    git("commit", "--allow-empty", "-m", "first")
    log = repo / ".git" / "logs" / "refs" / "heads" / "main"
    log.unlink()
    if content is not None:
        log.write_text(content)

    assert by_name(repo)["main"].created_at is None


def test_linked_worktree_shares_branches_and_reflogs(repo, git, tmp_path):
    git("commit", "--allow-empty", "-m", "first", at=T0)
    worktree = tmp_path / "worktree"
    git("worktree", "add", "-b", "side", str(worktree), at=T0 + 50)

    branches = by_name(worktree)

    assert branches["side"].is_current and not branches["main"].is_current
    assert branches["side"].created_at == T0 + 50
    assert branches["main"].created_at == T0


def test_detached_head(repo, git):
    git("commit", "--allow-empty", "-m", "first")
    git("checkout", "--detach")

    assert get_head_label(str(repo)) == f"detached at {git('rev-parse', '--short', 'HEAD')}"
    assert not by_name(repo)["main"].is_current


def test_resolve_repo_root(repo, git, tmp_path):
    subfolder = repo / "a" / "b"
    subfolder.mkdir(parents=True)
    bare = tmp_path / "bare.git"
    git("init", "--bare", str(bare))

    assert resolve_repo_root(str(repo)) == str(repo)
    assert resolve_repo_root(str(subfolder)) == str(repo)
    assert resolve_repo_root(str(bare)) == str(bare)


def test_inherited_git_dir_is_ignored(repo, git, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))

    assert resolve_repo_root(str(repo)) == str(repo)


def test_errors_are_git_errors(tmp_path):
    with pytest.raises(GitError, match="not a git repository"):
        resolve_repo_root(str(tmp_path))
    with pytest.raises(GitError, match="Folder not found"):
        list_branches(str(tmp_path / "missing"))
