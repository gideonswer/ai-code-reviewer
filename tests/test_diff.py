from app.diff import FilePatch, parse_git_diff, parse_hunks, snippet_as_patch

PATCH = """@@ -10,4 +10,5 @@ def handler():
     a = 1
-    b = 2
+    b = 3
+    c = 4
     return a"""


def test_line_numbers_follow_the_new_file():
    hunk = parse_hunks(PATCH)[0]
    kinds = [(l.kind, l.old_no, l.new_no) for l in hunk.lines]
    assert kinds == [(" ", 10, 10), ("-", 11, None), ("+", None, 11), ("+", None, 12), (" ", 12, 13)]


def test_commentable_and_added_lines():
    fp = FilePatch(path="app.py", patch=PATCH)
    assert fp.added_lines == {11: "    b = 3", 12: "    c = 4"}
    assert fp.commentable_lines == {10, 11, 12, 13}
    assert (fp.additions, fp.deletions) == (2, 1)


def test_nearest_added_line_snaps_small_offsets():
    fp = FilePatch(path="app.py", patch=PATCH)
    assert fp.nearest_added_line(12) == 12
    assert fp.nearest_added_line(14) == 12
    assert fp.nearest_added_line(40) is None


def test_parse_git_diff_splits_files(example_diff):
    files = parse_git_diff(example_diff)
    assert [f.path for f in files] == ["billing/refunds.py", "web/static/receipt.js"]
    assert files[0].additions == 21


def test_new_file_status():
    diff = "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n"
    (fp,) = parse_git_diff(diff)
    assert fp.status == "added" and fp.path == "new.py" and fp.added_lines == {1: "x = 1", 2: "y = 2"}


def test_plain_snippet_becomes_an_added_file():
    (fp,) = parse_git_diff("import os\nos.system(cmd)\n")
    assert fp.path == "snippet.py"
    assert fp.added_lines == {1: "import os", 2: "os.system(cmd)"}


def test_numbered_rendering_marks_added_lines():
    text = snippet_as_patch("a\nb", "x.txt").numbered()
    assert "+    1 | a" in text and "+    2 | b" in text
