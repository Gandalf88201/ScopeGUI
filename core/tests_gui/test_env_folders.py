"""The cluster environment file decides where Sources, Systems and Computations are: any names, anywhere (for instance 1-Sources,
2-Systems, 3-Computations, or Sources on a scratch disk). The GUI reads them at Test connection and uses them for every upload, run,
download and queue check. Runs through the fake ssh of test_remote: no real host is contacted."""
import os
import pytest

from scope.gui import backend, remote, transfer
from test_remote import isolated, scope_link, local, WATER          # noqa: F401  (isolated is autouse: temp HOME, fake ssh)

INPUT = ("&environment\n   requested_procs = 2\n/\n&options\n   want_submit = False\n/\n&job_data\n   branch = 'demo'\n   workflow = '*'\n   job = 'opt'\n"
         "   hierarchy = 1\n   requisites = []\n   constrains = ['self']\n/\n&qc_data\n   software = 'g16'\n   comp_type = 'opt'\n/\n")

@pytest.fixture
def odd(tmp_path):
    """A cluster whose environment uses the code owner's names, with Sources outside the project folder (a 'scratch' disk)."""
    root = tmp_path / "cluster_proj"
    env, info = backend.create_environment("odd", str(tmp_path / "scratch" / "1-Sources"), str(root / "2-Systems"), str(root / "3-Computations"), str(root))
    return remote.Profile("fake", "fakehost", scope_link(str(tmp_path / "bin")), "", str(root), info.filepath)

def probe_folders(p: remote.Profile) -> tuple:
    """Test connection as the Cluster page does it: the checks, and the Profile with the folders the test read."""
    import scope
    res = remote.run_script(p, remote.probe_script(p)); probe = remote.parse_probe(res.stdout)
    folders = remote.folders_from_probe(p.remote_env, probe)
    return {c.name: c for c in remote.evaluate_probe(p, res, scope.__version__)}, remote.Profile(**{**p.__dict__, **remote.folders_of(p.remote_env, folders)}), folders

def test_any_folder_names_pass_the_connection_test(odd, tmp_path):
    by, p, folders = probe_folders(odd)
    assert "Folder layout" not in by                                          # names and places are the environment's business
    assert by["Environment folders"].status == "ok" and "1-Sources" in by["Environment folders"].detail
    assert not any(c.status == "fail" for c in by.values())
    assert remote.known_folders(p) and folders["env"] == odd.remote_env
    assert remote.cluster_dir(p, "sources") == str(tmp_path / "scratch" / "1-Sources")
    assert remote.cluster_dir(p, "computations") == odd.remote_root + "/3-Computations"
    assert not remote.needs_project_setup(list(by.values()), remote.parse_probe(remote.run_script(odd, remote.probe_script(odd)).stdout))

def test_folders_of_another_environment_file_are_not_used(odd):
    _, _, folders = probe_folders(odd)
    assert remote.folders_of(odd.remote_env, folders) and remote.folders_of(odd.remote_env + ".other", folders) == {}
    assert remote.folders_of(odd.remote_env, {}) == {} and remote.folders_from_probe(odd.remote_env, {"env": {"object_type": "x"}}) == {}

def test_before_a_test_the_old_layout_is_assumed():
    p = remote.Profile("c", "h", "/s", "", "~/proj", "~/proj/scope_env_c.npy")
    assert not remote.known_folders(p)
    assert [remote.cluster_dir(p, k) for k, _ in remote.FOLDER_KINDS] == ["~/proj/Sources", "~/proj/Systems", "~/proj/Computations"]

def test_missing_and_locked_folders(odd, tmp_path):
    os.rmdir(tmp_path / "scratch" / "1-Sources")
    by, _, _ = probe_folders(odd)
    assert by["Environment folders"].status == "warn" and "Upload creates" in by["Environment folders"].detail
    os.makedirs(tmp_path / "scratch" / "1-Sources"); os.chmod(tmp_path / "scratch" / "1-Sources", 0o500)
    try:
        by, _, _ = probe_folders(odd)
        assert by["Environment folders"].status == "fail" and "cannot be written" in by["Environment folders"].detail
    finally: os.chmod(tmp_path / "scratch" / "1-Sources", 0o700)

def test_upload_run_and_download_use_the_environment_folders(odd, local, tmp_path):
    """The whole cycle with 1-Sources / 2-Systems / 3-Computations: files land where SCOPE looks, `set_path --from_env` points the
    uploaded system there, the calculations appear in 3-Computations, and the download and the listing read from it."""
    env, info = local
    _, p, _ = probe_folders(odd)
    inp = tmp_path / "opt.scope"; inp.write_text(INPUT)
    assert remote.run_script(p, remote.remote_dirs_script(p, "water")).ok
    assert all(r.ok for _, r, _ in remote.sync(remote.upload_items(p, info, "water", [str(inp)]), dry_run=False))
    assert os.path.isfile(tmp_path / "scratch" / "1-Sources" / "water" / "water.xyz")
    assert os.path.isfile(os.path.join(odd.remote_root, "2-Systems", "water", "water.npy"))
    assert not os.path.exists(os.path.join(odd.remote_root, "Systems")) and not os.path.exists(os.path.join(odd.remote_root, "Sources"))
    script = remote.run_script_text(p, "water", [odd.remote_root + "/inputs/opt.scope"])
    assert "--from_env" in script and script.index("set_path") < script.index(" run ")
    res = remote.run_script(p, script, timeout=120)
    assert res.ok, res.stdout + res.stderr
    assert os.path.isdir(os.path.join(odd.remote_root, "3-Computations", "water", "demo"))
    from scope.read_write import load_binary
    system = load_binary(os.path.join(odd.remote_root, "2-Systems", "water", "water.npy"))
    assert system.computations_path == os.path.join(odd.remote_root, "3-Computations", "water") + "/"   # no longer the laptop's folder
    listing = transfer.parse_listing(remote.run_script(p, transfer.listing_script(p, "water")).stdout)
    assert listing["exists"] and listing["system"] is not None
    assert all(r.ok for _, r, _ in remote.sync(remote.download_items(p, info, "water"), dry_run=False))
    assert os.path.isdir(os.path.join(info.computations_path, "water", "demo"))

def test_an_older_scope_without_from_env_is_repointed_by_its_python(odd, local, tmp_path, monkeypatch):
    """A SCOPE on the cluster whose `set_path` does not know --from_env: the run script does the same change with SCOPE's Python."""
    env, info = local
    _, p, _ = probe_folders(odd)
    old = tmp_path / "oldbin"; old.mkdir(); real = p.scope_bin
    (old / "scope").write_text(f'#!/bin/bash\nif [ "$1" = set_path ]; then echo "usage: scope set_path [-n ENV] [-s SYS]"; exit 0; fi\nexec {real} "$@"\n'); (old / "scope").chmod(0o755)
    (old / "python").write_text(f'#!/bin/bash\nexec {os.path.join(os.path.dirname(real), "python")} "$@"\n'); (old / "python").chmod(0o755)   # a wrapper keeps the venv (a symlink would lose it)
    p = remote.Profile(**{**p.__dict__, "scope_bin": str(old / "scope")})
    inp = tmp_path / "opt.scope"; inp.write_text(INPUT)
    assert remote.run_script(p, remote.remote_dirs_script(p, "water")).ok
    assert all(r.ok for _, r, _ in remote.sync(remote.upload_items(p, info, "water", [str(inp)]), dry_run=False))
    res = remote.run_script(p, remote.run_script_text(p, "water", [odd.remote_root + "/inputs/opt.scope"]), timeout=120)
    assert res.ok and "System paths set from the environment" in res.stdout, res.stdout + res.stderr
    assert os.path.isdir(os.path.join(odd.remote_root, "3-Computations", "water", "demo"))

def test_queue_matching_uses_the_environment_computations_folder():
    job = lambda d, n="x": remote.QueuedJob("1", "RUNNING", n, d, "")
    jobs = [job("/scratch/u/3-Computations/water/demo"), job("/home/u/proj/Computations/water/demo"), job("/elsewhere/water", "water_opt")]
    found = remote.jobs_by_system(jobs, "/home/u/proj", ["water"], "", "/scratch/u/3-Computations")
    assert [j.workdir for j in found["water"]] == ["/scratch/u/3-Computations/water/demo"]           # outside the project, but in its Computations
    old = remote.jobs_by_system(jobs, "/home/u/proj", ["water"])                                        # no folder given: <root>/Computations, as before
    assert [j.workdir for j in old["water"]] == ["/home/u/proj/Computations/water/demo"]
    linked = remote.jobs_by_system([remote.QueuedJob("2", "PENDING", "x", "/gpfs/s/3-C/water", "/gpfs/s/3-C/water")], "/home/u/proj", ["water"], "", "/scratch/3-C", "/gpfs/s/3-C")
    assert len(linked["water"]) == 1                                                                     # reached through a link
    assert remote.queued_jobs({"jobs": jobs, "comp_real": ""}, "/home/u/proj", "water", "/scratch/u/3-Computations")[0].workdir.startswith("/scratch")

def test_scripts_name_the_environment_folders(odd):
    _, p, _ = probe_folders(odd)
    made = remote.remote_dirs_script(p, "water")
    assert "1-Sources/water" in made and "2-Systems/water" in made and "3-Computations/water" in made
    listing = remote.list_runs_script(p)
    assert "SYSD=" in listing and "3-Computations" in listing and '"$SYSD"/*/' in listing
    started = remote.detached_run_script(p, "water", [odd.remote_root + "/inputs/opt.scope"], check_files=True)
    assert 'B="$(cd "$SYSD"' in started and "/Systems" not in started.split("SCOPE_GUI_RUN_BODY")[0]
    keep = remote.run_script_text(p, "water", ["/x.scope"], keep_going=True)
    assert "COMP=" in keep and "3-Computations" in keep

def test_profiles_never_store_the_folders():
    p = remote.Profile("c1", "h", "/s", "", "/p", "/e", remote_sources="/a", remote_systems="/b", remote_computations="/c")
    remote.save_profile(p); saved = remote.load_profiles()["c1"]
    assert (saved.remote_sources, saved.remote_systems, saved.remote_computations) == ("", "", "")

def test_workspace_remembers_the_folders():
    from scope.gui import workspaces
    ws = workspaces.create("W"); ws.remote_env = "/e"; ws.remote_folders = {"env": "/e", "sources": "/a", "systems": "/b", "computations": "/c"}; workspaces.save(ws)
    again = workspaces.load("W")
    assert again.remote_folders == ws.remote_folders and remote.folders_of(again.remote_env, again.remote_folders)["remote_systems"] == "/b"

def test_workspaces_sharing_one_environment_share_one_lock_per_system(odd, tmp_path):
    """Two workspaces with different project folders but the same environment file use the same Systems and Computations folders:
    the second start of a system must see the first one's lock (the run files are kept next to the environment file)."""
    _, p1, _ = probe_folders(odd)
    p2 = remote.Profile(**{**p1.__dict__, "remote_root": str(tmp_path / "another_project")})
    assert remote.work_dir(p1) == remote.work_dir(p2) == os.path.dirname(odd.remote_env)
    os.makedirs(os.path.join(remote.work_dir(p1), "logs", "run_water.lock"))                 # p1 is starting a run of water right now
    for p in (p1, p2):
        got = remote.parse_started(remote.run_script(p, remote.detached_run_script(p, "water", [])).stdout)
        assert got == {"state": "busy", "pid": "starting"}, got
    assert not (tmp_path / "another_project" / "logs").exists()

def test_run_files_go_next_to_the_environment_file(odd):
    _, p, _ = probe_folders(odd)
    env_dir = os.path.dirname(odd.remote_env)
    assert remote.work_dir(remote.Profile("c", "h", "/s", "", "~/proj", "~/envs/scope_env_x.npy")) == "~/envs"
    assert remote.work_dir(remote.Profile("c", "h", "/s", "", "~/proj", "~/scope_env_x.npy")) == "~"
    assert remote.work_dir(remote.Profile("c", "h", "/s", "", "~/proj", "")) == "~/proj"
    assert f"{env_dir}/inputs" in remote.remote_dirs_script(p, "water") and f"ROOT={env_dir}" in remote.list_runs_script(p)
    assert [d for _, d, k in remote.upload_items(p, remote.backend.EnvInfo(*[""] * len(remote.backend.EnvInfo.__dataclass_fields__)), "water", ["/x/opt.scope"]) if k == "input"] == [f"fakehost:{env_dir}/inputs/"]
