import os

from app.file_diff import ADDED, CONTEXT, HUNK, MAX_LINES, REMOVED, parse_patch
from app.git_service import list_changed_files, list_commits, load_file_diff


def last_diff(repo, git, whole_file=False, path=None):
    """Commit everything and return the diff of `path`, or of the only file."""
    git("add", "-A")
    git("commit", "-m", "change")
    commit = list_commits(str(repo), "main", ["main"], False, 0, 1).commits[0]
    files = list_changed_files(str(repo), commit)
    (file,) = [f for f in files if path in (None, f.path)]
    return load_file_diff(str(repo), commit, file, whole_file)


def write(repo, git, name, content):
    (repo / name).write_bytes(content)
    git("add", "-A")
    git("commit", "-m", "before")


def summary(diff):
    return [(line.kind, line.text, line.old_number, line.new_number) for line in diff.lines]


def texts(diff):
    return [(left and left.text, right and right.text) for left, right in diff.rows]


def marked(line):
    return [line.text[start:end] for start, end in line.changed_ranges]


def test_context_and_whole_file(repo, git):
    lines = [f"line {i}\n" for i in range(1, 21)]
    write(repo, git, "f", "".join(lines).encode())
    lines[9] = "changed\n"
    (repo / "f").write_text("".join(lines))

    short = last_diff(repo, git)

    assert summary(short)[:2] == [(HUNK, "@@ -7,7 +7,7 @@", None, None), (CONTEXT, "line 7", 7, 7)]
    assert (REMOVED, "line 10", 10, None) in summary(short)
    assert (ADDED, "changed", None, 10) in summary(short)
    assert len(short.lines) == 9

    git("commit", "--amend", "-m", "again")
    commit = list_commits(str(repo), "main", ["main"], False, 0, 1).commits[0]
    whole = load_file_diff(str(repo), commit, list_changed_files(str(repo), commit)[0], True)
    assert len(whole.lines) == 21 and HUNK not in {line.kind for line in whole.lines}


def test_added_then_deleted_file(repo, git):
    (repo / "f").write_text("a\nb\n")
    assert texts(last_diff(repo, git)) == [(None, "a"), (None, "b")]
    (repo / "f").unlink()
    assert texts(last_diff(repo, git)) == [("a", None), ("b", None)]


def test_lines_that_look_like_headers(repo, git):
    write(repo, git, "f", b"-- old\n@@ -1 +1 @@\n")
    (repo / "f").write_bytes(b"++ new\n@@ -1 +1 @@\n")

    assert summary(last_diff(repo, git)) == [
        (REMOVED, "-- old", 1, None), (ADDED, "++ new", None, 1), (CONTEXT, "@@ -1 +1 @@", 2, 2)]


def test_changed_words(repo, git):
    write(repo, git, "f", "total = año(1)\ncompletely different\n".encode())
    (repo / "f").write_text("total = mes(1)\nx\n")

    (left, right), (other_left, other_right) = last_diff(repo, git).rows

    assert (marked(left), marked(right)) == (["año"], ["mes"])
    assert (marked(other_left), marked(other_right)) == ([], [])


def test_line_endings(repo, git):
    write(repo, git, "f", b"same\r\none\rtwo\r\n")
    (repo / "f").write_bytes(b"same\none\rtwo!\r\n")

    diff = last_diff(repo, git)

    assert texts(diff) == [("same␍", "same"), ("one␍two", "one␍two!")]


def test_missing_final_newline(repo, git):
    write(repo, git, "f", b"a")
    (repo / "f").write_bytes(b"a\n")

    assert texts(last_diff(repo, git)) == [("a", "a"), ("\\ No newline at end of file", None)]


def test_files_without_lines_to_show(repo, git):
    (repo / "empty").touch()
    assert last_diff(repo, git).note == "The file is empty"
    write(repo, git, "bin", b"\0\1")
    (repo / "bin").write_bytes(b"\0\2")
    assert last_diff(repo, git).note.startswith("Binary file")
    write(repo, git, "a", b"1\n2\n")
    git("mv", "a", "b")
    assert last_diff(repo, git).note == "File renamed, with no changes to its content"
    os.chmod(repo / "b", 0o755)
    assert last_diff(repo, git).note == "File permissions changed, with no changes to its content"


def test_renamed_file_with_wildcards_in_its_name(repo, git):
    write(repo, git, "old", b"1\n2\n3\n4\n5\n")
    (repo / "old").unlink()
    (repo / "n[ew]*").write_bytes(b"1\n2\n3\n4\nfive\n")
    (repo / "new").write_bytes(b"unrelated\n")

    diff = last_diff(repo, git, path="n[ew]*")

    assert texts(diff)[-1] == ("5", "five") and len(diff.rows) == 5


def test_user_config_does_not_affect_parsing(repo, git):
    write(repo, git, "f", b"a\n\nb\n")
    for key, value in (("color.ui", "always"), ("diff.suppressBlankEmpty", "true"), ("diff.noprefix", "true"),
                       ("diff.external", "false"), ("diff.context", "0")):
        git("config", key, value)
    (repo / "f").write_bytes(b"a\n\nc\n")

    assert texts(last_diff(repo, git)) == [("a", "a"), ("", ""), ("b", "c")]


def test_huge_diffs_are_cut():
    size = MAX_LINES + 10
    diff = parse_patch(f"@@ -0,0 +1,{size} @@\n" + "+x\n" * size)

    assert len(diff.lines) == MAX_LINES and "first 20,000 lines" in diff.note
