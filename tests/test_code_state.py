import subprocess

from gamekit import code_state


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def checkout(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "gamekit").mkdir()
    (tmp_path / "gamekit" / "x.py").write_text("a = 1\n")
    (tmp_path / "games").mkdir()
    (tmp_path / "games" / "g.yaml").write_text("description: x\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "c")
    return tmp_path


def test_clean_dirty_and_untracked(tmp_path):
    root = checkout(tmp_path)
    clean = code_state.code_state(root)
    assert clean["dirty"] == 0 and clean["diff_sha"] is None and len(clean["commit"]) >= 7
    (root / "games" / "g.yaml").write_text("description: y\n")     # specs have versions of their own
    assert code_state.code_state(root)["dirty"] == 0
    (root / "gamekit" / "x.py").write_text("a = 2\n")
    one = code_state.code_state(root)
    assert one["dirty"] == 1 and one["diff_sha"]
    (root / "gamekit" / "y.py").write_text("b = 1\n")              # an untracked module changes the sha
    two = code_state.code_state(root)
    assert two["dirty"] == 1 and two["diff_sha"] != one["diff_sha"]
    assert code_state.code_state(root) == two                      # same code, same sha


def test_outside_git(tmp_path):
    assert code_state.code_state(tmp_path) == {"commit": None, "dirty": None, "diff_sha": None}
