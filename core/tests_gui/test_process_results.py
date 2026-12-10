"""Process results. On a cluster `scope run` submits the jobs and ends; SCOPE reads their outputs, and starts the next step of each workflow,
only when it runs again. A newcomer forgets that second run, so the Cluster page offers it as a button, which lights up only when no job of
the system is left in the queue and every output SCOPE has not read yet finished and converged."""
import inspect
import os
import time

from scope.gui import remote
from test_remote import isolated, local, cluster, folders_for               # noqa: F401  (fixtures; isolated keeps the real GUI settings safe)
from test_runs_queue import fake_tool, write_log
from test_runs_outlive_window import until

QE_OK = "     bfgs converged in   5 scf cycles\n     convergence has been achieved in  7 iterations\n   JOB DONE.\n"
QE_SCF_BAD = "     convergence NOT achieved after 100 iterations: stopping\n   JOB DONE.\n"
QE_SCF_RETRIED = "     convergence NOT achieved after 100 iterations\n     convergence has been achieved in 12 iterations\n   JOB DONE.\n"   # the last message counts
QE_BFGS_BAD = "     The maximum number of steps has been reached.\n   JOB DONE.\n"
QE_TIME = "     Maximum CPU time exceeded\n   JOB DONE.\n"
QE_NSCF = "     Band Structure Calculation\n   JOB DONE.\n"                     # no SCF message at all: still a good end
QE_RUNNING = "     total energy = -34.1 Ry\n"
G16_OK = " Normal termination of Gaussian 16 at Mon Nov 23.\n Normal termination of Gaussian 16 at Mon Nov 23.\n"
G16_BAD = " Normal termination of Gaussian 16 at Mon Nov 23.\n Convergence failure -- run terminated.\n Error termination via Lnk1e.\n"

def make_outputs(root: str, system: str, outputs: dict, saved: float, written: float) -> str:
    """The system file saved at `saved`; each output (name: text) with its input beside it, written at `written`. Returns the system's Computations folder."""
    sysdir = os.path.join(root, "Systems", system); comp = os.path.join(root, "Computations", system); demo = os.path.join(comp, "demo")
    os.makedirs(sysdir, exist_ok=True); os.makedirs(demo, exist_ok=True)
    npy = os.path.join(sysdir, f"{system}.npy"); open(npy, "w").write("system\n"); os.utime(npy, (saved, saved))
    for name, text in outputs.items():
        out = os.path.join(demo, name); base, ext = os.path.splitext(out)
        open(base + {".out": ".input", ".log": ".com"}[ext], "w").write("input\n")
        open(out, "w").write(text); os.utime(out, (written, written))
    return comp

def outcomes_of(p, system: str) -> dict:
    res = remote.run_script(p, remote.outcome_script(p, system), timeout=60)
    assert res.ok, res.stderr
    got = remote.parse_outcomes(res.stdout); assert not got.pop("cut")
    return {k: sorted(v) for k, v in got.items()}

# ---- the check on the cluster (the real shell script, on the stand-in cluster)
def test_each_new_output_is_classified_as_scope_would_read_it(cluster):
    root = cluster.remote_root.rstrip("/"); now = time.time()
    comp = make_outputs(root, "water", {"opt.out": QE_OK, "scf.out": QE_SCF_BAD, "retried.out": QE_SCF_RETRIED, "relax.out": QE_BFGS_BAD, "slow.out": QE_TIME,
                                        "bands.out": QE_NSCF, "running.out": QE_RUNNING, "g.log": G16_OK, "gbad.log": G16_BAD, "gopen.log": " SCF Done\n"}, now - 3600, now - 60)
    open(os.path.join(comp, "slurm-123.out"), "w").write("JOB DONE\n")                                 # a scheduler log, no input beside it: not a calculation
    old = os.path.join(comp, "demo", "before.out"); open(old.replace(".out", ".input"), "w").write("i"); open(old, "w").write("junk\n"); os.utime(old, (now - 7200, now - 7200))   # read already
    heavy = os.path.join(comp, "demo", "w.save"); os.makedirs(heavy); open(os.path.join(heavy, "x.input"), "w").write("i"); open(os.path.join(heavy, "x.out"), "w").write("junk\n")
    assert outcomes_of(cluster, "water") == {"converged": ["demo/bands.out", "demo/g.log", "demo/opt.out", "demo/retried.out"],
                                             "unconverged": ["demo/gbad.log", "demo/relax.out", "demo/scf.out", "demo/slow.out"],
                                             "unfinished": ["demo/gopen.log", "demo/running.out"]}

def test_a_system_name_with_a_space_and_a_system_never_run(cluster):
    root = cluster.remote_root.rstrip("/"); now = time.time()
    make_outputs(root, "my mol", {"opt.out": QE_OK}, now - 3600, now - 60)
    assert outcomes_of(cluster, "my mol") == {"converged": ["demo/opt.out"], "unconverged": [], "unfinished": []}
    assert outcomes_of(cluster, "absent") == {"converged": [], "unconverged": [], "unfinished": []}
    assert remote.parse_outcomes("__SCOPE_GUI_OUTCOME__ converged demo/a.out\n") is None                # cut short: not a verdict

def test_the_markers_are_those_scope_itself_parses():
    from scope.software.quantum_espresso import qe_parse
    from scope.software.gaussian import g16_parse
    qe, g16 = inspect.getsource(qe_parse), inspect.getsource(g16_parse)
    for marker in (remote.QE_DONE, remote.QE_TIME, *remote.QE_SCF, *remote.QE_BFGS): assert f'"{marker}"' in qe or f"'{marker}'" in qe, marker
    for marker in remote.G16_END: assert f'"{marker}"' in g16, marker

# ---- when the button may light up
def test_blockers_come_before_the_check():
    J = remote.QueuedJob; base = {"active": [], "scheduler": "slurm", "jobs": [], "unread": {"water": 2}}
    blocker = lambda **kw: remote.process_blocker({**base, **kw}, "water", "/p", "/p/Computations")
    assert blocker() == ""
    assert "still active" in blocker(active=[("water", "12", "/p/logs/run_water_1.log")])
    assert "cannot be read" in blocker(scheduler="error") and "cannot be read" in blocker(scheduler=None)
    assert "1 job(s)" in blocker(jobs=[J("5", "RUNNING", "water_wf", "/p/Computations/water/demo")])
    assert "Nothing to process" in blocker(unread={})
    assert blocker(jobs=[J("6", "RUNNING", "other_wf", "/p/Computations/other")]) == ""                # another system's job does not block

def test_only_converged_results_make_it_ready():
    ready, text = remote.process_verdict({"converged": ["a.out"], "unconverged": [], "unfinished": []}, "water")
    assert ready and "finished and converged" in text
    ready, text = remote.process_verdict({"converged": ["a.out"], "unconverged": ["b.out"], "unfinished": ["c.out"]}, "water")
    assert not ready and "1 did not converge and 1 did not finish (b.out, c.out)" in text and "Run on the cluster" in text
    assert not remote.process_verdict({"converged": [], "unconverged": [], "unfinished": []}, "water")[0]
    assert not remote.process_verdict(None, "water")[0]
    assert "Process results" in remote.unread_text(2, "water") and "Run on the cluster again" in remote.unread_text(2, "water")

# ---- on the Cluster page
def test_the_button_lights_up_once_the_jobs_finished_and_converged(local, cluster, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from scope.gui.window import MainWindow
    app = QApplication.instance() or QApplication([])
    env, info = local; p = cluster; root = p.remote_root.rstrip("/"); now = time.time()
    win = MainWindow(); win.session.set_environment(env, info); tab = win.remote_tab
    tab.name.setText("fake"); tab.host.setEditText(p.host); tab.scope_bin.setText(p.scope_bin); tab.root.setText(p.remote_root); tab.env_file.setText(p.remote_env)
    tab.folders = folders_for(p); assert tab.save_profile(); tab.refresh_systems(); tab.system.setCurrentText("water")
    write_log(root, "water", "20261120_101500", 0)
    def settled(fn):
        def check():
            app.processEvents(); return not tab.busy and fn()
        return until(check, 30)
    assert not tab.process_btn.isEnabled()

    # 1. the run ended, its job still waits in the queue: not yet, and the page will look again
    make_outputs(root, "water", {"opt.out": QE_RUNNING}, now - 3600, now - 60)
    fake_tool(tmp_path, monkeypatch, "squeue", f'echo "5|RUNNING|water_wf_opt_r1|{root}/Computations/water/demo"\n')
    tab.after_run_ended(p, "water")
    assert settled(lambda: "still in the scheduler queue" in tab.status.text())
    assert not tab.process_btn.isEnabled() and tab.check_timer.isActive() and "Process results lights up" in tab.log.toPlainText()

    # 2. the job left the queue but its output did not converge: still not, and the page says what to do
    make_outputs(root, "water", {"opt.out": QE_SCF_BAD}, now - 3600, now - 30)
    fake_tool(tmp_path, monkeypatch, "squeue", "true\n")
    tab.after_run_ended(p, "water")
    assert settled(lambda: "did not converge" in tab.process_btn.toolTip())
    assert not tab.process_btn.isEnabled() and not tab.check_timer.isActive() and "did not converge" in tab.status.text()

    # 3. converged: the button lights up and starts the processing run
    make_outputs(root, "water", {"opt.out": QE_OK}, now - 3600, now - 10)
    tab.after_run_ended(p, "water")
    assert settled(lambda: tab.process_btn.isEnabled())
    assert "finished and converged" in tab.status.text()
    calls = []; monkeypatch.setattr(tab, "run_remote", lambda process=False: calls.append(process))
    tab.process_btn.click(); assert calls == [True]

    # 4. the system list is refilled (a download, a save on another page): the same system stays ready
    win.session.systemsChanged.emit(); app.processEvents(); assert tab.process_btn.isEnabled()
    # another system: not for it; back again: found again only at the next look
    tab.system.addItem("other"); tab.system.setCurrentText("other"); assert not tab.process_btn.isEnabled()
    tab.system.setCurrentText("water"); assert not tab.process_btn.isEnabled()
    tab.after_run_ended(p, "water"); assert settled(lambda: tab.process_btn.isEnabled())
    # any new run makes the verdict stale, even one that then fails or is only stopped being watched
    tab.begin_watch(p, "water", f"{root}/logs/none.log"); assert not tab.process_btn.isEnabled()
    tab.stop_watching(); assert not tab.process_btn.isEnabled()

    # 5. SCOPE ran again and saved: nothing left to process
    os.utime(os.path.join(root, "Systems", "water", "water.npy"))
    tab.after_run_ended(p, "water")
    assert settled(lambda: "Download results" in tab.status.text()) and not tab.process_btn.isEnabled()
    assert "Nothing to process" in tab.process_btn.toolTip()

def test_while_the_window_stays_open_the_button_lights_up_by_itself(local, cluster, tmp_path, monkeypatch):
    """The newcomer's case: the run ended with its jobs in the queue, and the window stays open until they have finished."""
    from PySide6.QtWidgets import QApplication
    from scope.gui.window import MainWindow
    app = QApplication.instance() or QApplication([])
    env, info = local; p = cluster; root = p.remote_root.rstrip("/"); now = time.time()
    win = MainWindow(); win.session.set_environment(env, info); tab = win.remote_tab
    tab.system.setCurrentText("water"); write_log(root, "water", "20261120_101500", 0)
    def settled(fn):
        def check():
            app.processEvents(); return not tab.busy and fn()
        return until(check, 30)
    make_outputs(root, "water", {"opt.out": QE_RUNNING}, now - 3600, now - 60)
    fake_tool(tmp_path, monkeypatch, "squeue", f'echo "5|PENDING|water_wf_opt_r1|{root}/Computations/water/demo"\n')
    tab.after_run_ended(p, "water")
    assert settled(lambda: tab.check_timer.isActive()) and tab.checking == (p, "water") and not tab.process_btn.isEnabled()
    monkeypatch.setattr(remote, "shares_connection", lambda: True); monkeypatch.setattr(remote, "connection_alive", lambda p: False)
    tab.recheck(); app.processEvents(); time.sleep(0.5); app.processEvents()
    assert tab.check_timer.isActive() and not tab.process_btn.isEnabled()                              # not connected: the timer does not log in
    make_outputs(root, "water", {"opt.out": QE_OK}, now - 3600, now - 10); fake_tool(tmp_path, monkeypatch, "squeue", "true\n")
    monkeypatch.setattr(remote, "connection_alive", lambda p: True)
    tab.recheck()                                                                                      # what the 3-minute timer does
    assert settled(lambda: tab.process_btn.isEnabled())
    assert not tab.check_timer.isActive() and "finished and converged" in tab.status.text()

def test_a_listing_too_long_to_check_is_not_ready(cluster, monkeypatch):
    root = cluster.remote_root.rstrip("/"); now = time.time()
    make_outputs(root, "water", {"a.out": QE_OK, "b.out": QE_OK, "c.out": QE_OK}, now - 3600, now - 60)
    monkeypatch.setattr(remote, "MAX_OUTCOMES", 2)
    res = remote.run_script(cluster, remote.outcome_script(cluster, "water"), timeout=60); got = remote.parse_outcomes(res.stdout)
    assert got["cut"] and len(got["converged"]) == 2
    ready, text = remote.process_verdict(got, "water"); assert not ready and "too many new outputs" in text

def test_the_confirmation_says_the_next_steps_start(local, cluster, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from scope.gui.window import MainWindow
    QApplication.instance() or QApplication([])
    env, info = local; p = cluster
    win = MainWindow(); win.session.set_environment(env, info); tab = win.remote_tab
    class Report:
        ok, want_submit, software, path = True, True, "qe", "/x/water_opt.input"
    monkeypatch.setattr(tab, "need", lambda: (p, info, "water")); monkeypatch.setattr(win.session, "reports", [Report()])
    monkeypatch.setattr(tab, "update_review", lambda: None); monkeypatch.setattr(tab, "source_checks", lambda *a: [])    # the review table needs full input reports
    asked = []; monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a: (asked.append((title, text)), QMessageBox.No)[1])
    tab.process_ready = "water"; tab.run_remote(process=True)
    title, text = asked[-1]
    assert title == "Process results" and "next step of each workflow" in text and "the jobs of the next steps WILL be submitted" in text
    assert tab.process_ready == "water"                                                                 # declined: nothing started, still offered
    tab.run_remote(); assert asked[-1][0] == "Run on the cluster" and "jobs WILL be submitted" in asked[-1][1]
