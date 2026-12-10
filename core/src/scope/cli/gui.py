import os
import subprocess
import sys
from pathlib import Path

def gui_parser(subparsers):
    parser = subparsers.add_parser("gui", help="Opens the graphical interface", description="Opens the SCOPE graphical interface. The first time, if PySide6 is not installed, a private virtual environment with PySide6 is created automatically (internet needed, about a minute); it is reused afterwards.")
    parser.add_argument("-n", "--env_path", help="Path to an Environment binary to open at start")
    parser.add_argument("--reset-env", action="store_true", help="Delete the private GUI environment (it is created again at the next start if PySide6 is missing)")
    parser.add_argument("--check", action="store_true", help="Build the window, print a one-line report and exit (to test an installation)")
    parser.add_argument("--foreground", action="store_true", help="Keep the GUI attached to this terminal and show its messages here")
    parser.set_defaults(func=gui)

def _start_detached_gui(argv: list) -> int:
    """Starts the window independently of the terminal and logs its output."""
    from platformdirs import user_log_dir

    log_path = Path(user_log_dir("scope")) / "gui.log"
    command  = [sys.executable, "-u", "-c", "from scope.cli.main import main; main()", *argv, "--foreground"]
    detach   = {"creationflags": subprocess.DETACHED_PROCESS} if os.name == "nt" else {"start_new_session": True}
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **detach)
    except OSError as exc:
        print(f"SCOPE: could not start the GUI in the background ({exc}). Try scope gui --foreground.", file=sys.stderr)
        return 1
    print(f"SCOPE GUI launch started. Log: {log_path}", flush=True)
    return 0

def gui(args):
    from scope.cli import gui_env
    if args.reset_env:
        try: gui_env.remove(gui_env.env_dir()); print(f"Removed {gui_env.env_dir()}")
        except RuntimeError as exc: print(f"SCOPE: {exc}", file=sys.stderr); sys.exit(1)
    argv = ["gui"] + (["-n", args.env_path] if args.env_path else []) + (["--check"] if args.check else []) + (["--foreground"] if args.foreground else [])
    if not gui_env.pyside_available():
        sys.exit(gui_env.ensure_gui_python(argv, log=lambda m: print(m, file=sys.stderr, flush=True)))
    if not (args.check or args.foreground):
        sys.exit(_start_detached_gui(argv))
    try:
        from scope.gui.window import main
    except ImportError as exc:
        print(f"The graphical interface could not load PySide6 ({exc}). If it is a missing system library, install it; otherwise reset with:  scope gui --reset-env", file=sys.stderr)
        sys.exit(1)
    sys.exit(main(args.env_path, check=args.check))
