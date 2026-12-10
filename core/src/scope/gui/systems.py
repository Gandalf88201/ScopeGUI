"""Systems, their Sources and their States, as SCOPE holds them, for the Systems page (no Qt).

The hierarchy is: a System (one file, Systems/<system>/<system>.npy) holds Sources (molecules or cells, each from its own .xyz or
.cif), and each Source holds States: 'initial' when it is imported, then the geometries and results calculations write. A Workflow
is one Source inside one Branch; a job reads one State of its source (istate) and writes one (fstate).

Charge and spin belong to the atoms in SCOPE: the total of a source is the sum of its atoms' values, and every state of the source
uses that total. An .xyz carries neither, so an imported source starts with every atom at charge 0 and spin 0 (an RDKit molecule brings its
formal charges and radicals). Those values are shown as unconfirmed until the user confirms or changes them (the source then carries
gui_charge_spin = 'user'). Sources come from XYZ files, cell2mol cells or RDKit molecules: see FORMATS.

Reading a system file loads a Python pickle: only files the user created or trusts are read (the same rule as the rest of the GUI).
Source edits go through edit(): it refuses while a local run is active, keeps a copy of the file first, and saves.
"""
import os
import shutil
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from scope.gui import backend

METAL_BLOCKS = ("d", "f")
KEEP_BACKUPS = 10                                                           ## copies of a system file kept by edits and downloads

#############
### Tree  ###
#############
@dataclass
class StateInfo:
    """One State of a source: what it holds."""
    name:         str
    has_geometry: bool
    has_energy:   bool
    n_freqs:      int
    n_comps:      int

@dataclass
class SourceInfo:
    """One Source of a system.

    Attributes:
        kind (str):          'molecule', 'cell', … (SCOPE's object_subtype).
        charge, spin (int):  Totals (sums of the atoms' values); spin is 2S (alpha minus beta), as SCOPE stores it. None if unknown.
        electrons (int):     Electrons of the neutral atoms (charge not applied).
        origin (str):        'user' (set or confirmed in the GUI) or 'default' (what the import gave: see default_note).
        fmt (str):           The format the source was imported from (see FORMATS); 'xyz' for sources made before the GUI recorded it.
        branches (list):     Branches with a Workflow for this source.
    """
    name:      str
    kind:      str
    formula:   str
    natoms:    int
    charge:    "int | None"
    spin:      "int | None"
    electrons: "int | None"
    origin:    str
    states:    list = field(default_factory=list)
    branches:  list = field(default_factory=list)
    fmt:       str  = "xyz"

    @property
    def multiplicity(self) -> "int | None":
        return None if self.spin is None else self.spin + 1

    @property
    def parity_ok(self) -> "bool | None":
        """Whether the number of electrons (after the charge) and the spin agree: an even count needs an even 2S, an odd one an odd 2S."""
        return spin_parity_ok(self.electrons, self.charge, self.spin)

    @property
    def summary(self) -> str:
        """'charge 0 · spin 2S=0 (singlet) · SCOPE default'."""
        if self.charge is None or self.spin is None: return "charge and spin not set"
        text = f"charge {self.charge:+d} · 2S={self.spin} ({multiplicity_word(self.spin + 1)})" if self.charge else f"charge 0 · 2S={self.spin} ({multiplicity_word(self.spin + 1)})"
        return text + (" · SCOPE default, not confirmed" if self.origin != "user" else "")

@dataclass
class SystemTree:
    name:     str
    file:     str
    sources:  list
    branches: list

def multiplicity_word(m: int) -> str:
    return {1: "singlet", 2: "doublet", 3: "triplet", 4: "quartet", 5: "quintet", 6: "sextet", 7: "septet"}.get(m, f"multiplicity {m}")

def spin_parity_ok(electrons: "int | None", charge: "int | None", spin: "int | None") -> "bool | None":
    if electrons is None or charge is None or spin is None: return None
    return (electrons - charge) % 2 == spin % 2 and spin >= 0

def lowest_spin(electrons: int, charge: int) -> int:
    """The lowest 2S that agrees with the electron count: 0 for an even count, 1 for an odd one."""
    return (electrons - charge) % 2

def charge_spin_problem(electrons: "int | None", charge: "int | None", spin: "int | None") -> str:
    """Describes an incompatible charge and 2S, or returns an empty string."""
    if charge is None or spin is None: return "Enter a charge and a spin (2S) for this source."
    if spin < 0: return "The spin (2S, alpha minus beta electrons) cannot be negative."
    if spin_parity_ok(electrons, charge, spin) is not False: return ""
    low = lowest_spin(electrons, charge)
    return f"{electrons - charge} electrons cannot have 2S = {spin}: use 2S = {low}, {low + 2}, …"

def atoms_of(source: object) -> list:
    if not hasattr(source, "atoms"):
        try: source.set_atoms()
        except Exception: return []
    return list(getattr(source, "atoms", []) or [])

def electrons_of(source: object) -> "int | None":
    atoms = atoms_of(source)
    try: return int(sum(int(a.atnum) for a in atoms)) if atoms else int(getattr(source, "eleccount"))
    except Exception: return None

def totals(source: object) -> tuple:
    """(charge, spin) as SCOPE computes them (sums over the atoms), or None where an atom has no value."""
    atoms = atoms_of(source)
    charge = int(sum(a.charge for a in atoms)) if atoms and all(hasattr(a, "charge") for a in atoms) else None
    spin   = int(sum(a.spin for a in atoms)) if atoms and all(hasattr(a, "spin") for a in atoms) else None
    return charge, spin

def source_info(source: object, branches: list=()) -> SourceInfo:
    charge, spin = totals(source)
    states = [StateInfo(str(st.name), getattr(st, "coord", None) is not None and len(getattr(st, "coord", []) or []) > 0,
                        bool(getattr(st, "results", {}) or {}) and (getattr(st, "results", {}) or {}).get("energy") is not None,
                        len(getattr(st, "freqs_cm", None) or []), len(getattr(st, "computations", None) or []))
              for st in getattr(source, "states", []) or []]
    return SourceInfo(str(source.name), str(getattr(source, "object_subtype", "")), str(getattr(source, "formula", "")), len(getattr(source, "labels", []) or []),
                      charge, spin, electrons_of(source), getattr(source, "gui_charge_spin", "default"), states, list(branches),
                      getattr(source, "gui_source_format", "cell2mol" if getattr(source, "object_type", "") == "cell" else "xyz"))

def default_note(fmt: str) -> str:
    """Where the charge and spin of a source come from while the user has not confirmed them."""
    return {"xyz":      "SCOPE's import default: every atom has charge 0 and spin 0, because an .xyz file has neither.",
            "rdkit":    "Read from the RDKit molecule: each atom's formal charge and radical electrons (2S = their number).",
            "cell2mol": "As SCOPE imported the cell2mol cell."}.get(fmt, "What the import gave.")

def tree_from(system: object) -> SystemTree:
    used = {}
    for br in getattr(system, "branches", []) or []:
        for wf in getattr(br, "workflows", []) or []:
            name = getattr(getattr(wf, "source", None), "name", wf.name)
            used.setdefault(str(name).lower(), []).append(br.name)
    sources = [source_info(s, sorted(set(used.get(str(s.name).lower(), [])))) for s in getattr(system, "sources", []) or []]
    return SystemTree(str(system.name), str(getattr(system, "system_file", "")), sources, [br.name for br in getattr(system, "branches", []) or []])

def read_tree(system_file: str) -> SystemTree:
    from scope.gui.results import load_quietly
    system, _ = load_quietly(system_file)
    if getattr(system, "object_type", None) != "system": raise ValueError(f"Not a System binary file: {system_file}")
    return tree_from(system)

_names_cache = {}
def source_names(system_file: str) -> list:
    """Source names of a system file (cached while the file does not change); [] if it cannot be read."""
    from scope.gui.results import fingerprint
    key = (os.path.abspath(system_file), fingerprint(system_file))
    if key not in _names_cache:
        try: _names_cache[key] = [s.name for s in read_tree(system_file).sources]
        except Exception: _names_cache[key] = []
    return _names_cache[key]

@dataclass
class AtomRow:
    index:      int
    label:      str
    charge:     "int | None"
    spin:       "int | None"
    neighbours: list

def adjacency(source: object) -> list:
    """SCOPE's connectivity matrix of a source as a list of 0/1 rows ([] if SCOPE cannot give one)."""
    adj = getattr(source, "adjmat", None)
    if adj is None:
        try: source.get_adjmatrix()
        except Exception: return []
        adj = getattr(source, "adjmat", None)
    try: return [[1 if v else 0 for v in row] for row in adj]
    except TypeError: return []

def atom_rows(source: object) -> list:
    atoms, adj = atoms_of(source), adjacency(source)
    labels = list(getattr(source, "labels", []) or [])
    rows = []
    for i, label in enumerate(labels):
        a = atoms[i] if i < len(atoms) else None
        nb = [j for j, v in enumerate(adj[i]) if v and j != i] if i < len(adj) else []
        rows.append(AtomRow(i, label, getattr(a, "charge", None), getattr(a, "spin", None), nb))
    return rows

def find_source(system: object, name: str) -> object:
    for s in getattr(system, "sources", []) or []:
        if str(s.name).lower() == name.lower(): return s
    raise KeyError(f"No source '{name}' in system '{getattr(system, 'name', '?')}'")

#############
### Edits ###
#############
def stamp() -> str:
    """A time stamp that two calls in the same second never share (backups, logs and run records use it)."""
    return backend.unique_stamp()

def backup(path: str) -> str:
    """Copies a file to <path>.bak-<time>_<id> and returns the copy's path ('' if there was nothing to copy)."""
    if not os.path.isfile(path): return ""
    target = f"{path}.bak-{stamp()}"; shutil.copy2(path, target)
    import glob
    for old in sorted(glob.glob(glob.escape(path) + ".bak-*"))[:-KEEP_BACKUPS]:          ## oldest first: keep the newest KEEP_BACKUPS
        try: os.remove(old)
        except OSError: pass
    return target

def edit_blocked(env_path: str, system: str) -> str:
    """Why the system file cannot be changed now ('' if it can): a run of it is active from this environment on this computer."""
    run = backend.active_local_run(env_path, system) if env_path else None
    if run: return f"A run of '{system}' is active on this computer (started {time.strftime('%H:%M', time.localtime(run['started']))}). It saves the system file when it ends and would overwrite this change: wait for it to end."
    return ""

CLUSTER_NOTE = ("Only this computer's copy changes. If this system also runs on a cluster, upload it before the next cluster run, and do not "
                "download the cluster's system file over it afterwards: that would bring back the old values.")

@contextmanager
def edit(env: object, system: str, env_path: str=""):
    """Loads a system for a change and saves it when the block ends without error. Refuses while a run of it is active here; keeps a copy
    of the file first. Yields the System (paths pointed at this computer's folders, nothing created). env_path is the environment file as
    the window opened it (runs are recorded with that path; the path stored inside the environment can be out of date)."""
    from scope.gui import results
    env_path = env_path or getattr(env, "filepath", "")
    why = edit_blocked(env_path, system)
    if why: raise ValueError(why)
    obj, _ = results.open_system(env, system)
    yield obj
    path = results.system_file(env, system)
    backup(path)
    obj.save(path)
    if obj.should_save: raise OSError(f"Could not save {path}")

SYSTEM_FOLDERS = (("Systems", "systems_path"), ("Sources", "sources_path"), ("Computations", "computations_path"))

def import_folder(filepath: str, system: object, label: str, attr: str) -> str:
    """Finds a companion folder in the saved system's project or archive before using its recorded path."""
    folder = Path(filepath).absolute().parent
    if folder.name == system.name and folder.parent.name.lower() == "systems":
        adjacent = folder.parent.parent / label / system.name
        if adjacent.is_dir(): return str(adjacent)
    return getattr(system, attr, "") or ""

def import_system(env: object, filepath: str, system: object, computations: str="") -> str:
    """Copies a saved System and available project files into another environment and adapts the copy's paths."""
    from scope.read_write import save_binary

    name = getattr(system, "name", "")
    if getattr(system, "object_type", "") != "system" or not isinstance(name, str) or not backend.SAFE_NAME.fullmatch(name):
        raise ValueError("Choose a saved SCOPE System with a valid system name.")
    origins = {"Sources": import_folder(filepath, system, "Sources", "sources_path"),
               "Computations": computations or import_folder(filepath, system, "Computations", "computations_path")}
    if system.branches and not os.path.isdir(origins["Computations"] or ""): raise ValueError("Choose the folder containing this system's computations.")
    destinations = {label: os.path.join(getattr(env, attr), name) for label, attr in SYSTEM_FOLDERS}
    for folder in destinations.values():
        if os.path.lexists(folder): raise FileExistsError(f"'{name}' already has a folder here: {folder}")
        if any(os.path.isdir(src) and Path(folder).resolve().is_relative_to(Path(src).resolve()) for src in origins.values()):
            raise ValueError(f"The destination must be outside the original source and computation folders: {folder}")
    with ExitStack() as stack:
        staged = {}
        for label, dest in destinations.items():
            parent = os.path.dirname(dest); os.makedirs(parent, exist_ok=True)
            stage = stack.enter_context(tempfile.TemporaryDirectory(prefix=".scope-import-", dir=parent))
            staged[label] = os.path.join(stage, name)
            original = origins.get(label) or ""
            if os.path.isdir(original): shutil.copytree(original, staged[label], symlinks=True)
            else: os.mkdir(staged[label])

        original_dir = os.path.dirname(os.path.abspath(filepath))
        markers = [f"{branch.name}_{status}" for branch in system.branches for status in ("FINISHED", "TERMINATED")]
        for marker in markers:
            if not backend.SAFE_NAME.fullmatch(marker): continue
            src = os.path.join(original_dir, marker)
            if os.path.isfile(src): shutil.copy2(src, os.path.join(staged["Systems"], marker))

        published = []
        try:
            for label in ("Sources", "Computations", "Systems"):
                dest = destinations[label]
                if os.path.lexists(dest): raise FileExistsError(f"'{name}' already has a folder here: {dest}")
                if label == "Systems":
                    if not system.set_paths_from_environment(env, create_folders=False): raise ValueError("Could not adapt the system paths.")
                    system.should_save = False
                    if not save_binary(system, os.path.join(staged[label], f"{name}.npy")): raise OSError(f"Could not save '{name}'.")
                os.rename(staged[label], dest); published.append(label)
        except Exception:
            for label in reversed(published): os.rename(destinations[label], staged[label])
            raise
    return name

def retire_system(info: object, name: str, archive: bool) -> str:
    """Moves a system's three local folders into a recoverable Archive or Trash entry."""
    from scope.gui.notebooks import project_folder

    if not backend.SAFE_NAME.fullmatch(name): raise ValueError(f"Invalid system name: {name}")
    why = edit_blocked(info.filepath, name)
    if why: raise ValueError(why)
    parts = [(label, os.path.join(getattr(info, attr), name)) for label, attr in SYSTEM_FOLDERS]
    parts = [(label, path) for label, path in parts if os.path.lexists(path)]
    if not parts: raise FileNotFoundError(f"No local folders found for '{name}'.")
    target = os.path.join(project_folder(info), "Archive" if archive else "Trash", f"{name}-{stamp()}")
    if any(os.path.islink(path) or not os.path.isdir(path) for _, path in parts): raise ValueError(f"'{name}' has a project folder that is not an ordinary directory.")
    if any(Path(target).resolve().is_relative_to(Path(src).resolve()) for _, src in parts):
        raise ValueError("The Archive or Trash folder must be outside the system's folders.")
    os.makedirs(target)
    moved = []
    try:
        for label, src in parts:
            dest = os.path.join(target, label, name)
            os.makedirs(os.path.dirname(dest))
            shutil.move(src, dest); moved.append((src, dest))
    except Exception:
        for src, dest in reversed(moved): shutil.move(dest, src)
        raise
    return target

def remove_sources(env: object, system: str, names: list, env_path: str="") -> None:
    """Removes the given sources from a System and backs up the old system file."""
    with edit(env, system, env_path) as obj:
        for name in names: find_source(obj, name)
        for name in names: obj.remove_source(name)

def check_source_name(name: str) -> str:
    name = name.strip().lower().replace(" ", "_")
    if not backend.SAFE_NAME.match(name): raise ValueError(f"'{name}' is not a safe source name. Use letters, digits, '_', '-' or '.', with no spaces (SCOPE builds file names from it).")
    return name

## The formats a source can come from. The user says which one (a file's extension proves nothing: a pickle can have any name).
FORMATS = (("xyz",      "XYZ coordinates (.xyz text file)"),
           ("cell2mol", "cell2mol cell (.gmol, a pickled Cell)"),
           ("rdkit",    "RDKit molecule (a pickled Mol)"))
FORMAT_LABELS = dict(FORMATS)

def guess_format(path: str) -> str:
    """The format to propose first for a file (the user can change it)."""
    ext = os.path.splitext(path)[1].lower()
    return {".gmol": "cell2mol", ".xyz": "xyz", ".pkl": "rdkit", ".pickle": "rdkit"}.get(ext, "xyz")

def matching_cif(gmol_path: str) -> str:
    """The .cif next to a cell2mol file, as scope_sco expects it in the same folder ('' when there is not exactly one)."""
    folder = os.path.dirname(os.path.abspath(gmol_path))
    try: cifs = sorted(f for f in os.listdir(folder) if f.lower().endswith(".cif"))
    except OSError: return ""
    stem = os.path.splitext(os.path.basename(gmol_path))[0].lower().replace("cell_", "", 1)
    same = [f for f in cifs if os.path.splitext(f)[0].lower() == stem]
    return os.path.join(folder, (same or cifs)[0]) if len(same) == 1 or len(cifs) == 1 else ""

def read_xyz_text(path: str) -> tuple:
    """(labels, coordinates) of an XYZ file, read as SCOPE's read_xyz does (atom lines after the two header lines) but whatever the file's
    extension (SCOPE's own reader insists on '.xyz'). A count on the first line must match the atoms read."""
    name = os.path.basename(path)
    try:
        with open(path, encoding="utf-8") as fh: lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError) as exc: raise ValueError(f"{name} cannot be read as an XYZ text file ({type(exc).__name__})") from None
    labels, coord = [], []
    for line in lines[2:]:
        parts = line.split()
        if len(parts) != 4: continue
        try: coord.append([float(x) for x in parts[1:]]); labels.append(parts[0])
        except ValueError: continue
    if not labels: raise ValueError(f"No atoms could be read from {name} as an XYZ file (a count, a comment line, then 'Element x y z' lines)")
    first = lines[0].strip() if lines else ""
    if first.isdigit() and int(first) != len(labels): raise ValueError(f"{name}: the first line says {first} atoms, but {len(labels)} were read")
    return labels, coord

def read_xyz_source(path: str) -> object:
    from scope.classes_specie import Molecule
    return Molecule(*read_xyz_text(path))

def read_rdkit_source(path: str) -> tuple:
    """A SCOPE Molecule from a pickled RDKit Mol, with the atoms' formal charges and radical electrons. Only labels and coordinates are
    kept (no RDKit object goes into the system file, so SCOPE can load it on a cluster without RDKit). Returns (molecule, charges, spins)."""
    from scope.classes_specie import Molecule
    from scope.read_write import load_binary
    name = os.path.basename(path)
    try: from rdkit import Chem
    except ImportError: raise ValueError("RDKit is not installed in the Python of this window, so an RDKit molecule cannot be read") from None
    try: mol = load_binary(path)
    except Exception as exc: raise ValueError(f"{name} cannot be read as a pickled RDKit molecule ({type(exc).__name__}: {exc})") from None
    if isinstance(mol, (bytes, bytearray)):
        try: mol = Chem.Mol(bytes(mol))
        except Exception: pass
    if not isinstance(mol, Chem.Mol): raise ValueError(f"{name} holds a {type(mol).__name__}, not an RDKit molecule (Mol)")
    if mol.GetNumConformers() == 0: raise ValueError(f"{name}: the molecule has no 3D coordinates (no conformer). Make one first, for instance AllChem.EmbedMolecule(mol)")
    mol.UpdatePropertyCache(strict=False)
    if any(a.GetNumImplicitHs() for a in mol.GetAtoms()):
        raise ValueError(f"{name}: some hydrogens are implicit (they have no coordinates). Add them first: Chem.AddHs(mol, addCoords=True)")
    labels = [a.GetSymbol() for a in mol.GetAtoms()]
    coord  = [[float(x) for x in xyz] for xyz in mol.GetConformer().GetPositions()]
    return Molecule(labels, coord), [int(a.GetFormalCharge()) for a in mol.GetAtoms()], [int(a.GetNumRadicalElectrons()) for a in mol.GetAtoms()]

def read_cell2mol_source(gmol: str, cif: str, system: object) -> object:
    """Reads a cell2mol cell and attaches CIF metadata when supplied."""
    from scope.read_write import load_binary
    from scope.classes_cell import import_cell
    from scope.classes_cif import Cif
    name = os.path.basename(gmol)
    try: import cell2mol.tmcharge_common                                        # noqa: F401  (the classes the pickle refers to)
    except ImportError: raise ValueError("cell2mol is not installed in the Python of this window, so a cell2mol cell cannot be read") from None
    try: old = load_binary(gmol)
    except Exception as exc: raise ValueError(f"{name} cannot be read as a cell2mol cell ({type(exc).__name__}: {exc})") from None
    if not hasattr(old, "labels") or not (hasattr(old, "coord") or hasattr(old, "pos")): raise ValueError(f"{name} holds a {type(old).__name__}, not a cell2mol cell")
    cell = import_cell(old)
    if cell is None: raise ValueError(f"{name}: cell2mol flagged warnings while interpreting this cell (its warning_list), so SCOPE does not import it")
    if cif:
        try: cif_obj = Cif(os.path.basename(cif), cif)
        except Exception as exc: raise ValueError(f"SCOPE could not read {os.path.basename(cif)} as a .cif ({type(exc).__name__}: {exc})") from None
    if type(system).__name__ == "System_sco":
        from scope_sco.sco_classes import convert_to_sco_cell
        cell = convert_to_sco_cell(cell)
        if cell is None: raise ValueError(f"{name}: scope_sco could not convert the cell")
        cell.get_FeN6_molecules(); cell.get_spin_and_phase_data()
    if cif: cell.associate_cif(cif_obj); cif_obj.associate_cell(cell)
    return cell

def source_files(fmt: str, path: str, name: str, cif: str, folder: str) -> list:
    """Lists the paths to copy for a source. Cell2mol cells and any CIF metadata go in a separate source folder."""
    if fmt == "cell2mol":
        base = os.path.basename(path); gmol = base if base.startswith("Cell") and base.endswith(".gmol") else f"Cell_{name}.gmol"
        files = [(path, os.path.join(folder, name, gmol))]
        if not cif: return files
        cbase = os.path.basename(cif); cifname = cbase if cbase.lower().endswith(".cif") else f"{name}.cif"
        return files + [(cif, os.path.join(folder, name, cifname))]
    ext = ".xyz" if fmt == "xyz" else (os.path.splitext(path)[1] or ".pkl")
    return [(path, os.path.join(folder, f"{name}{ext}"))]

def attach_source(system: object, env: object, system_name: str, fmt: str, path: str, name: str, cif: str="") -> str:
    """Reads a file in the given format, copies it (and a cell2mol .cif) into the system's Sources folder, and adds it to the System as a
    Source. Refuses a name the system already has and a copy that would replace another file. Returns the source name."""
    if fmt not in FORMAT_LABELS: raise ValueError(f"Unknown format {fmt!r}")
    name = check_source_name(name)
    if any(str(s.name).lower() == name for s in getattr(system, "sources", []) or []): raise ValueError(f"System '{system_name}' already has a source named '{name}'")
    if not os.path.isfile(path): raise ValueError(f"{path} does not exist")
    atomic = None
    if fmt == "xyz": obj = read_xyz_source(path)
    elif fmt == "rdkit": obj, *atomic = read_rdkit_source(path)
    else: obj = read_cell2mol_source(path, cif, system)
    copies = source_files(fmt, path, name, cif, os.path.join(env.sources_path, system_name))
    for src, dst in copies:
        if os.path.exists(dst) and os.path.abspath(src) != os.path.abspath(dst): raise ValueError(f"{dst} already exists; choose another source name")
    if fmt == "cell2mol":
        obj.set_path(copies[0][1])
        if cif: obj.cif.path = copies[1][1]
    system.add_source(name, obj)
    added = find_source(system, name); added.gui_source_format = fmt
    if atomic: apply_atomic(added, *atomic)
    made = []                                                               ## copied last, and removed again if a copy fails: a retry finds no leftover
    try:
        for src, dst in copies:
            if os.path.abspath(src) == os.path.abspath(dst): continue
            os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(src, dst); made.append(dst)
    except OSError as exc:
        for dst in made:
            try: os.remove(dst)
            except OSError: pass
        raise ValueError(f"Could not copy {os.path.basename(src)} into the Sources folder: {exc}") from None
    return name

def add_source(env: object, system: str, fmt: str, path: str, name: str, cif: str="", env_path: str="") -> str:
    """Adds a file as a new Source of an existing System (not a new System), in the format the user chose (see FORMATS). The name is
    given explicitly (an .xyz called 'fe.hs.xyz' would otherwise be cut at the first dot). Returns the source name."""
    with edit(env, system, env_path) as obj:
        name = attach_source(obj, env, system, fmt, path, name, cif)
    return name

def add_source_xyz(env: object, system: str, xyz_path: str, name: str, env_path: str="") -> str:
    """add_source for an XYZ file."""
    return add_source(env, system, "xyz", xyz_path, name, env_path=env_path)

def create_system(env: object, name: str, files: list=()) -> str:
    """Creates ONE new System, empty or with Sources (for instance the high- and low-spin geometries of one compound). files is a list of
    (path, source name) for XYZ files, or (path, source name, format, cif). Returns the path of the saved system file. Refuses an existing system."""
    from scope.classes_system import System
    name = name.strip()
    if not backend.SAFE_NAME.match(name): raise ValueError(f"'{name}' is not a safe system name. Use letters, digits, '_', '-' or '.', with no spaces.")
    files = [tuple(f) + ("xyz", "")[len(f) - 2:] for f in files]
    names = [check_source_name(f[1]) for f in files]
    if len(set(names)) != len(names): raise ValueError("Two files would get the same source name: " + ", ".join(sorted({n for n in names if names.count(n) > 1})))
    if os.path.exists(os.path.join(env.systems_path, name, f"{name}.npy")): raise ValueError(f"System '{name}' already exists: add the files as its sources instead")
    system = System(name)
    for path, _, fmt, cif in files:
        if fmt == "xyz": read_xyz_source(path)
        elif fmt == "rdkit": read_rdkit_source(path)
        elif fmt == "cell2mol": read_cell2mol_source(path, cif, system)
        else: raise ValueError(f"Unknown format {fmt!r}")
    system.set_paths_from_environment(env, create_folders=True)
    os.makedirs(os.path.join(env.sources_path, name), exist_ok=True)
    for (path, _, fmt, cif), src in zip(files, names): attach_source(system, env, name, fmt, path, src, cif)
    system.create_folders(); system.save()
    if system.should_save: raise OSError(f"Could not save {system.system_file}")
    return system.system_file

def default_name(xyz_path: str) -> str:
    """A proposed source name from a file name: 'Fe HS.xyz' -> 'fe_hs'; dots inside the name are kept ('fe.hs.xyz' -> 'fe.hs')."""
    return os.path.splitext(os.path.basename(xyz_path))[0].strip().lower().replace(" ", "_")

def metal_index(source: object) -> int:
    """Index of the first d- or f-block atom (where a total spin or charge is stored), or 0."""
    for i, a in enumerate(atoms_of(source)):
        if getattr(a, "block", "") in METAL_BLOCKS: return i
    return 0

def apply_totals(source: object, charge: "int | None", spin: "int | None") -> int:
    """Puts each supplied total on the first metal, or atom 0, and zeros that property on the other atoms. Returns that atom's index."""
    atoms = atoms_of(source); where = metal_index(source)
    if not atoms: raise ValueError("This source has no atoms.")
    for i, a in enumerate(atoms):
        if charge is not None: a.set_charge(int(charge) if i == where else 0)
        if spin is not None: a.set_spin(int(spin) if i == where else 0)
    return where

def apply_atomic(source: object, charges: list, spins: list) -> None:
    atoms = atoms_of(source)
    if len(charges) != len(atoms) or len(spins) != len(atoms): raise ValueError(f"{len(atoms)} atoms, but {len(charges)} charges and {len(spins)} spins were given")
    for a, q, s in zip(atoms, charges, spins): a.set_charge(int(q)); a.set_spin(int(s))

def set_charge_spin(env: object, system: str, source: str, charge: "int | None"=None, spin: "int | None"=None, charges: "list | None"=None, spins: "list | None"=None, allow_parity: bool=False, env_path: str="") -> SourceInfo:
    """Sets the charge and spin of a source and saves the system. Either totals (charge, spin: 2S) or per-atom lists (charges, spins).
    Refuses a spin that does not agree with the electron count unless allow_parity. Marks the values as set by the user."""
    with edit(env, system, env_path) as obj:
        src = find_source(obj, source); electrons = electrons_of(src)
        new_q = sum(charges) if charges is not None else charge
        new_s = sum(spins) if spins is not None else spin
        if new_q is None or new_s is None: raise ValueError("Give both a charge and a spin")
        problem = charge_spin_problem(None if allow_parity else electrons, new_q, new_s)
        if problem: raise ValueError(problem)
        if charges is not None: apply_atomic(src, list(charges), list(spins))
        else: apply_totals(src, new_q, new_s)
        src.gui_charge_spin = "user"
        info = source_info(src)
    return info

def set_source_totals(env: object, sources: dict, charge: "int | None"=None, spin: "int | None"=None, env_path: str="") -> None:
    """Sets the supplied charge or 2S on selected sources, grouped by system name. Requires complete totals and a nonnegative 2S.
    Electron-count parity is advisory for these edits."""
    if charge is None and spin is None: raise ValueError("Enter a charge or a spin (2S).")
    with ExitStack() as edits:
        targets, problems = [], []
        for system, names in sources.items():
            obj = edits.enter_context(edit(env, system, env_path))
            for name in names:
                src = find_source(obj, name)
                q, s = totals(src)
                problem = charge_spin_problem(None, q if charge is None else charge, s if spin is None else spin) if atoms_of(src) else "This source has no atoms."
                if problem: problems.append(f"{system} / {name}: {problem}")
                targets.append(src)
        if problems: raise ValueError("\n".join(problems))
        for src in targets:
            apply_totals(src, charge, spin)
            if charge is not None and spin is not None: src.gui_charge_spin = "user"

def confirm_defaults(env: object, system: str, source: str, env_path: str="") -> SourceInfo:
    """Marks the current charge and spin of a source as checked by the user, without changing them."""
    with edit(env, system, env_path) as obj:
        src = find_source(obj, source); src.gui_charge_spin = "user"; info = source_info(src)
    return info

_tree_cache = {}
def cached_tree(system_file: str) -> "SystemTree | None":
    """read_tree, read again only when the file changes (the Run and Cluster pages ask often)."""
    from scope.gui.results import fingerprint
    key = (os.path.abspath(system_file), fingerprint(system_file))
    if key not in _tree_cache:
        try: _tree_cache[key] = read_tree(system_file)
        except Exception: _tree_cache[key] = None
    return _tree_cache[key]

def run_checks(system_file: str, software: list=()) -> list:
    """Warnings to show before a run: sources whose charge and spin are still the import default, or whose spin disagrees with the
    electron count; with Quantum ESPRESSO, sources with a non-zero charge (SCOPE's QE input requires a neutral state)."""
    tree = cached_tree(system_file)
    if tree is None: return []
    out = []
    for s in tree.sources:
        if s.origin != "user": out.append(f"Source '{s.name}': charge {s.charge} and 2S={s.spin} are not confirmed yet ({default_note(s.fmt)}) Check them on the Systems page.")
        if s.parity_ok is False: out.append(f"Source '{s.name}': {s.electrons - s.charge} electrons cannot have 2S={s.spin}. Fix the charge or the spin on the Systems page.")
        if "qe" in software and s.charge: out.append(f"Source '{s.name}': charge {s.charge:+d}, but SCOPE writes Quantum ESPRESSO inputs only for neutral states.")
    return out
