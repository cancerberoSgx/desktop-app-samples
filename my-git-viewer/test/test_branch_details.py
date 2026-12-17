from app.git_service import list_branches, list_changed_files, list_commits, load_history

T0 = 1_700_000_000


def commit(repo, git, name, at, content="x\n"):
    (repo / name).write_text(content)
    git("add", name)
    git("commit", "-m", f"add {name}", at=at)


def page(repo, branch, revisions=None, only_branch=False, skip=0, limit=50):
    revisions = revisions or [f"refs/heads/{branch}"]
    return list_commits(str(repo), branch, revisions, only_branch, skip, limit)


def subjects(result):
    return [c.subject for c in result.commits]


def test_merges_are_nested_under_the_merge_that_brought_them(repo, git):
    commit(repo, git, "base", T0)
    git("checkout", "-b", "feature")
    commit(repo, git, "feature1", T0 + 10)
    git("checkout", "-b", "sub")
    commit(repo, git, "sub1", T0 + 20)
    git("checkout", "feature")
    git("merge", "--no-ff", "-m", "merge sub", "sub", at=T0 + 30)
    git("checkout", "main")
    git("merge", "--no-ff", "-m", "merge feature", "feature", at=T0 + 40)
    commit(repo, git, "later", T0 + 50)

    events = load_history(str(repo), "main")

    assert [(e.title, e.timestamp, e.is_rebase) for e in events] == [("merge feature", T0 + 40, False)]
    assert [e.title for e in events[0].children] == ["merge sub"]
    # The merge itself, then exactly what it brought in.
    assert subjects(page(repo, "main", events[0].revisions)) == [
        "merge feature", "merge sub", "add sub1", "add feature1"]
    # On the feature branch that same merge is at the top level.
    assert [e.title for e in load_history(str(repo), "feature")] == ["merge sub"]


def test_octopus_merge(repo, git):
    commit(repo, git, "base", T0)
    for name in ("a", "b"):
        git("checkout", "-b", name, "main")
        commit(repo, git, f"file-{name}", T0 + 10)
    git("checkout", "main")
    git("merge", "--no-ff", "-m", "octopus", "a", "b", at=T0 + 20)

    (event,) = load_history(str(repo), "main")

    assert sorted(subjects(page(repo, "main", event.revisions))) == ["add file-a", "add file-b", "octopus"]


def test_rebase_is_found_in_the_reflog(repo, git):
    commit(repo, git, "base", T0)
    git("checkout", "-b", "feature")
    commit(repo, git, "feature1", T0 + 10)
    git("checkout", "main")
    commit(repo, git, "main1", T0 + 20)
    git("checkout", "feature")
    git("rebase", "main", at=T0 + 30)
    commit(repo, git, "feature2", T0 + 40)

    (event,) = load_history(str(repo), "feature")

    assert (event.is_rebase, event.timestamp) == (True, T0 + 30)
    assert event.title == f"Rebased onto {git('rev-parse', 'main')[:7]}"
    assert subjects(page(repo, "feature", event.revisions)) == ["add feature1"]


def test_history_without_a_reflog(repo, git):
    commit(repo, git, "base", T0)
    (repo / ".git" / "logs" / "refs" / "heads" / "main").unlink()

    assert load_history(str(repo), "main") == []


def test_only_branch_compares_with_the_default_branch(repo, git):
    commit(repo, git, "base", T0)
    git("checkout", "-b", "feature")
    commit(repo, git, "feature1", T0 + 10)

    everything = page(repo, "feature")
    only = page(repo, "feature", only_branch=True)
    main = page(repo, "main", only_branch=True)

    assert (subjects(everything), everything.default_branch) == (["add feature1", "add base"], "main")
    assert (subjects(only), only.total) == (["add feature1"], 1)
    assert (subjects(main), main.default_branch) == (["add base"], None)


def test_default_branch_comes_from_origin_and_includes_newer_remote_commits(repo, git, tmp_path):
    git("checkout", "-b", "trunk")
    commit(repo, git, "base", T0)
    commit(repo, git, "upstream", T0 + 10)
    clone = tmp_path / "clone"
    git("clone", str(repo), str(clone))
    git("checkout", "-b", "feature", cwd=clone)
    git("commit", "--allow-empty", "-m", "mine", at=T0 + 20, cwd=clone)
    git("branch", "-f", "trunk", "trunk~1", cwd=clone)  # Local trunk is behind.

    result = page(clone, "feature", only_branch=True)

    assert (subjects(result), result.default_branch) == (["mine"], "trunk")


def test_pages(repo, git):
    for i in range(5):
        git("commit", "--allow-empty", "-m", f"c{i}", at=T0 + i)

    second = page(repo, "main", skip=2, limit=2)

    assert (subjects(second), second.total) == (["c2", "c1"], 5)
    assert subjects(page(repo, "main", skip=4, limit=2)) == ["c0"]


def test_commit_details_and_changes(repo, git):
    commit(repo, git, "base", T0, "1\n2\n3\n")
    commit(repo, git, "other", T0)
    git("mv", "base", "renamed ñ")
    (repo / "other").unlink()
    (repo / "bin").write_bytes(b"\0\1")
    (repo / "tab\tname").write_text("a\nb\n")
    git("add", "-A")
    git("commit", "-m", "subject 9 files\n\nbody\nmore", at=T0 + 10)

    changed, _other, root = page(repo, "main").commits

    assert changed.message == "subject 9 files\n\nbody\nmore"
    assert (changed.author, changed.author_email, changed.authored_at) == ("Ada Tester", "ada@example.com", T0 + 10)
    assert (changed.files_changed, changed.insertions, changed.deletions) == (4, 2, 1)
    files = {f.path: f for f in list_changed_files(str(repo), changed)}
    assert {p: (f.status, f.old_path, f.insertions, f.deletions) for p, f in files.items()} == {
        "renamed ñ": ("Renamed", "base", 0, 0),
        "other": ("Deleted", None, 0, 1),
        "bin": ("Added", None, None, None),
        "tab\tname": ("Added", None, 2, 0),
    }
    assert [(f.status, f.path) for f in list_changed_files(str(repo), root)] == [("Added", "base")]


def test_merge_changes_are_relative_to_the_first_parent(repo, git):
    commit(repo, git, "base", T0)
    git("checkout", "-b", "feature")
    commit(repo, git, "feature1", T0 + 10)
    git("checkout", "main")
    git("merge", "--no-ff", "-m", "merge", "feature", at=T0 + 20)

    merge = page(repo, "main").commits[0]

    assert merge.files_changed == 1
    assert [f.path for f in list_changed_files(str(repo), merge)] == ["feature1"]


def test_user_config_does_not_affect_parsing(repo, git):
    commit(repo, git, "base", T0)
    for key, value in (("color.ui", "always"), ("log.showSignature", "true"), ("log.date", "iso"),
                       ("diff.renames", "false"), ("log.decorate", "full")):
        git("config", key, value)

    assert page(repo, "main").commits[0].insertions == 1
    assert load_history(str(repo), "main") == []
    assert [b.name for b in list_branches(str(repo))] == ["main"]


def test_shallow_clone(repo, git, tmp_path):
    for i in range(3):
        commit(repo, git, f"f{i}", T0 + i)
    clone = tmp_path / "clone"
    git("clone", "--depth=1", f"file://{repo}", str(clone))

    assert load_history(str(clone), "main") == []
    (only,) = page(clone, "main").commits
    assert len(list_changed_files(str(clone), only)) == 3
