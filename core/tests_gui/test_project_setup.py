"""The cluster environment on the Cluster page: the environment file decides where Sources, Systems and Computations are, so an
environment that works is used as it is, whatever its folders. When the test finds no environment at the path given, the page says
how to make one (`scope config` on the cluster) or to give an existing one: the GUI never copies an environment to a new folder."""
import os
import sys
import pytest

from scope.gui import backend, remote
from test_remote import isolated                                            # noqa: F401  (fixture: private HOME, fake ssh)

SCOPE_BIN = os.path.join(os.path.dirname(sys.executable), "scope")

@pytest.fixture
def working_env(tmp_path):
    """The environment that works on the cluster (made once with scope config): here a local one with a module set."""
    env, info = backend.create_environment("RUNS", str(tmp_path / "RUNS/Sources"), str(tmp_path / "RUNS/Systems"), str(tmp_path / "RUNS/Computations"), str(tmp_path))
    env.g16_module = "gaussian/16a3"; env.save(info.filepath)
    return info.filepath

# ---- the window
import time                                                                  # noqa: E402

def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])

def wait(app, fn, seconds=60):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if fn(): return True
        time.sleep(0.05)
    return False

def test_a_working_environment_of_another_folder_is_used_as_it_is(working_env, tmp_path):
    """The code owner's rule: connect to an environment that works and use its folders. The page neither flags it nor offers a copy of it
    for the project folder (the old "Folder layout" check did); the test reads its folders and Upload, Run and Download use them."""
    app = qapp(); from scope.gui.window import MainWindow
    from scope.gui import workspaces
    win = MainWindow(); tab = win.remote_tab
    tab.name.setText("hpc"); tab.host.setEditText("fakehost"); tab.scope_bin.setText(SCOPE_BIN); assert tab.save_profile()
    tab.env_file.setText(working_env)
    assert "press Test connection" in tab.folders_note.text()
    tab.test_connection(); assert wait(app, lambda: not tab.busy and tab.checks)
    by = {c.name: c.status for c in tab.checks}                                       # (Gaussian 16 fails: the fixture names a module that does not exist here)
    assert not tab.setup_note.isVisibleTo(tab) and "environment file" not in tab.status.text() and not tab.root.isVisibleTo(tab)
    assert (by["Cluster environment file"], by["Environment folders"], by["Run files"]) == ("ok", "ok", "ok") and "Folder layout" not in by
    assert tab.folders["env"] == working_env and tab.folders["systems"] == str(tmp_path / "RUNS" / "Systems")
    assert str(tmp_path / "RUNS" / "Systems") in tab.folders_note.text() and remote.known_folders(tab.current())
    assert workspaces.load(win.workspace.name).remote_folders == tab.folders                                                  # remembered with the workspace
    tab.env_file.setText(working_env + ".other"); assert not remote.known_folders(tab.current())                               # another file: test again

def test_a_new_cluster_without_a_working_environment_says_what_to_do(tmp_path):
    app = qapp(); from scope.gui.window import MainWindow
    win = MainWindow(); tab = win.remote_tab
    tab.name.setText("hpc"); tab.host.setEditText("fakehost"); tab.scope_bin.setText(SCOPE_BIN); assert tab.save_profile()
    assert "Project folder" not in tab.hint.text() and "root" not in remote.project_problems(tab.current())                  # only the environment file is asked
    tab.env_file.setText(str(tmp_path / "NEW/scope_env_NEW.npy"))
    tab.test_connection(); assert wait(app, lambda: not tab.busy and tab.checks) and tab.setup_note.isVisibleTo(tab)
    assert "scope config -n NAME" in tab.setup_note.text() and "card 2" in tab.status.text() and not hasattr(tab, "setup_btn")
    tab.env_file.setText(str(tmp_path / "OTHER.npy")); assert not tab.setup_note.isVisibleTo(tab)                               # the test was about the old file
