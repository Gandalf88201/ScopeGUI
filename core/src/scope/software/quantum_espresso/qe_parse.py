from math                    import isfinite
import re
from   scope.parse_general   import search_string
from   scope.geometry        import cellvec_2_cellparam
import scope.constants

bohr2angs = scope.constants.bohr2angs
ry2har    = scope.constants.ry2har

_SCF_CONVERGED = 'convergence has been achieved'
_SCF_FAILED    = 'convergence NOT achieved'
_SCF_BOUNDARIES = (
    'Program PWSCF', 'Final scf calculation at the relaxed structure', 'A final scf calculation at the relaxed structure',
    'Forces acting on atoms', 'Computing stress', 'BFGS Geometry Optimization', 'End of BFGS Geometry Optimization',
    'new conv_thr', 'Begin final coordinates', 'ATOMIC_POSITIONS', 'CELL_PARAMETERS', 'Final energy', 'JOB DONE.',
)

###############
### PARSING ###
###############
def parse_findiff_input(lines: list, natoms: int, debug: int=0):
    """Reads a SCOPE-generated periodic QE displacement input.

    Returns elemental labels, Angstrom coordinates, atomic masses in amu and
    Angstrom cell vectors, in input atom order. Requires ATOMIC_SPECIES and
    Angstrom ATOMIC_POSITIONS/CELL_PARAMETERS cards; malformed inputs raise
    ValueError. Numeric spin suffixes on SCOPE species names are removed.
    """
    species_idx, found_species = search_string('ATOMIC_SPECIES', lines, typ='first')
    coord_idx, found_coord     = search_string('ATOMIC_POSITIONS', lines, typ='first')
    cell_idx, found_cell       = search_string('CELL_PARAMETERS', lines, typ='first')
    if not (found_species and found_coord and found_cell): raise ValueError("PARSE_FINDIFF_INPUT: Missing species, positions or cell card")
    if 'angstrom' not in lines[coord_idx].lower() or 'angstrom' not in lines[cell_idx].lower(): raise ValueError("PARSE_FINDIFF_INPUT: Angstrom positions and cell vectors are required")

    species = {}
    for line in lines[species_idx+1:]:
        fields = line.split()
        if len(fields) != 3: break
        try: mass = float(fields[1])
        except ValueError: break
        species[fields[0]] = mass
    try:
        atoms  = [line.split() for line in lines[coord_idx+1:coord_idx+1+natoms]]
        labels = [atom[0].rstrip('0123456789.+-') for atom in atoms]
        coord  = [[float(value) for value in atom[1:4]] for atom in atoms]
        masses = [species[atom[0]] for atom in atoms]
        cell   = [[float(value) for value in line.split()] for line in lines[cell_idx+1:cell_idx+4]]
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError("PARSE_FINDIFF_INPUT: Could not read displacement geometry or masses") from exc
    if len(atoms) != natoms or any(len(row) != 3 for row in coord) or len(cell) != 3 or any(len(row) != 3 for row in cell): raise ValueError("PARSE_FINDIFF_INPUT: Incomplete positions or cell vectors")
    if debug > 0: print(f"PARSE_FINDIFF_INPUT: {natoms} atoms, positions in Angstrom, masses in amu")
    return labels, coord, masses, cell


def parse_start_scf(lines, debug=0):
    start_SCF, found  = search_string("Self-consistent Calculation", lines)
    return start_SCF, found

def parse_end_scf(lines, debug=0):
    end_SCF, found  = search_string("End of self-consistent calculation", lines)
    return end_SCF, found

def parse_scf_block_end(lines, start: int, stop: int) -> int:
    """Returns the exclusive end of an SCF cycle within its candidate line range."""
    for idx in range(start+1,stop):
        record = lines[idx].lstrip()
        # The end-of-iteration banner can precede bands, energy and accuracy.
        if record.startswith((_SCF_CONVERGED,_SCF_FAILED,'Maximum CPU time exceeded')): return idx+1
        if record.startswith(_SCF_BOUNDARIES): return idx
    return stop

def parse_scf_accuracies_from_step(lines: list, debug: int=0) -> list:
    """Returns the estimated SCF accuracies reported within one QE step."""
    linenums, found = search_string("estimated scf accuracy", lines)
    if not found: return []

    accuracies = []
    for linenum in linenums:
        try:                  accuracies.append(float(lines[linenum].split()[-2]))
        except (ValueError, IndexError):
            if debug > 0: print(f"PARSE_SCF_ACCURACIES: could not read line: {lines[linenum].rstrip()}")
    return accuracies

def parse_geometry_from_step(lines, debug: int=0):
    """Reads atom labels and Cartesian coordinates in Å from a QE site table or ATOMIC_POSITIONS card."""
    from math import isfinite
    start, card = search_string('ATOMIC_POSITIONS', lines, typ='first')
    if card:
        end, complete = search_string('output data', lines, typ='first', lowlim=start+1)
        if not complete: return None, None
        units = lines[start].lower()
        if 'angstrom' in units: scale = 1.0
        elif 'bohr' in units:   scale = bohr2angs
        else: return None, None
    else:
        start, sites = search_string('positions (alat units)', lines, typ='first')
        if not sites: return None, None
        # The startup site table gives Cartesian positions in units of alat.
        size, found = search_string('celldm(1)', lines, typ='first')
        if not found: size, found = search_string('lattice parameter (alat)', lines, typ='first')
        if not found: return None, None
        try: scale = float(lines[size].split('=',1)[1].split()[0])*bohr2angs
        except (ValueError, IndexError): return None, None
        if not isfinite(scale) or scale <= 0: return None, None
        end = len(lines)

    labels, coord = [], []
    try:
        for line in lines[start+1:end]:
            if card:
                fields = line.split()
                if len(fields) == 7 and all(flag in ('0','1') for flag in fields[4:]): fields = fields[:4]
                if len(fields) != 4: break
                label, x, y, z = fields
            else:
                if 'tau(' not in line: break
                atom, xyz = line.split('=',1)
                label = atom.split()[1]
                x, y, z = xyz.strip().strip('()').split()
            # Remove numeric spin/charge suffixes from species names, e.g. "Fe2+" -> "Fe"
            labels.append(label.rstrip('0123456789.+-'))
            coord.append([float(x)*scale, float(y)*scale, float(z)*scale])
    except (ValueError, IndexError): return None, None
    return (labels, coord) if labels else (None, None)

def parse_atom_counts(lines) -> list:
    """Returns indexed atom counts and resets the count at each pw.x banner."""
    indices, _ = search_string('number of atoms/cell',lines)
    banners, _ = search_string('Program PWSCF',lines)
    counts = [(idx,None) for idx in banners]
    for idx in indices:
        match = re.fullmatch(r'\s*number of atoms/cell\s*=\s*(\d+)\s*',lines[idx])
        if match and int(match[1]) > 0: counts.append((idx,int(match[1])))
    return sorted(counts)

def parse_forces_from_step(lines, debug: int=0, *, natoms: int | None=None):
    """Returns the first atomic-force table in Ry/Bohr, or None if malformed.

    Validates the number of rows against natoms or the preceding QE cell
    header when available. Contribution tables and scalar summaries are separate.
    """
    start, found = search_string('Forces acting on atoms',lines,typ='first')
    if not found: return None
    if natoms is None:
        counts = parse_atom_counts(lines[:start])
        if counts: natoms = counts[-1][1]

    forces = []
    for line in lines[start+1:]:
        fields, equals, components = line.partition('=')
        fields = fields.split()
        if not fields and not forces: continue
        if not fields or fields[0] != 'atom': break
        try:
            _, index, type_label, species, force_label = fields
            x, y, z = (float(value.replace('D','E').replace('d','e')) for value in components.split())
            if not equals or type_label != 'type' or force_label != 'force' or int(index) != len(forces)+1 or int(species) < 1:
                raise ValueError('invalid force row')
            if not all(isfinite(value) for value in (x,y,z)): raise ValueError('nonfinite force')
        except ValueError:
            if debug > 0: print(f"PARSE_FORCES: invalid atomic-force row: {line.rstrip()}")
            return None
        forces.append([x,y,z])
    else:
        # At EOF a known atom count can still establish that the table is complete.
        if natoms is None: return None
    if not forces or (natoms is not None and len(forces) != natoms):
        if debug > 0: print(f"PARSE_FORCES: read {len(forces)} atoms, expected {natoms}")
        return None
    return forces

def parse_force_summary_from_step(lines, debug: int=0) -> tuple[str | None,str | None]:
    """Returns QE's total force and SCF correction in Ry/Bohr as printed strings."""
    start, found = search_string('Forces acting on atoms',lines,typ='first')
    if not found: return None, None
    for line in lines[start+1:]:
        record = line.lstrip()
        if record.startswith(('Self-consistent Calculation',)+_SCF_BOUNDARIES): break
        match = re.fullmatch(r'Total\s+force\s*=\s*(\S+)(?:\s+Total\s+SCF\s+correction\s*=\s*(\S+))?\s*',record)
        if match: return match[1], match[2]
    return None, None

def parse_total_force_from_step(lines, debug: int=0):
    """Returns QE's printed scalar total force, or None when unavailable."""
    total_force, _ = parse_force_summary_from_step(lines,debug=debug)
    return total_force

#def parse_cell_vectors(lines, debug: int=0):
#    string = "CELL_PARAMETERS"
#    linenum, found = search_string(string, lines, typ="first")
#    if not found: return None
#    cellvec = []
#    cellvec.append(list(float(i) for i in lines[linenum+1].split()))
#    cellvec.append(list(float(i) for i in lines[linenum+2].split()))
#    cellvec.append(list(float(i) for i in lines[linenum+3].split()))
#    return cellvec

def parse_energy_from_step(lines, debug: int=0):
    string="Final energy   ="
    linenum, found = search_string(string, lines, typ="last")
    if found: val = float(lines[linenum].split()[3])
    else:
        string = "!    total energy              ="
        linenum, found  = search_string(string, lines, typ="last")
        if found: val = float(lines[linenum].split()[4])
        else: return None
    return val * ry2har

#def parse_hubbard_energy(lines, debug: int=0):
#    string = "Hubbard energy            ="
#    linenum = search_string(string, lines, typ="last")[0]
#    val = lines[linenum].split()[2]
#    return val * ry2har
#
#def parse_grimme_energy(lines, debug: int=0):
#    string = "DFT-D3 Dispersion         ="
#    linenum = search_string(string, lines, typ="last")[0]
#    val = lines[linenum].split()[2]
#    return val * ry2har
#
#def parse_total_energy(lines, debug: int=0):
#    string = "!    total energy"
#    linenum = search_string(string, lines, typ="last")[0]
#    val = lines[linenum].split()[2]
#    return val * ry2har

def parse_makov_from_step(lines, debug: int=0):
    string = "!    Total+Makov-Payne energy"
    linenum, found = search_string(string, lines, typ="last")
    if found: val = float(lines[linenum].split()[4]); 
    else: return None
    return val * ry2har

def parse_cpu_time(lines: str, debug: int=0):
    # To be implemented
    return float(0)

def parse_elapsed_time(lines: str, debug: int=0):
    line_elapsed, found_elapsed = search_string("PWSCF        :", lines, typ='last')
    if not found_elapsed: return float(0)

    eline = lines[line_elapsed]

    time = eline.split("WALL")[-2]
    time2 = time.split("CPU")[1].rstrip().lstrip()

    rest = time2
    days = float(0)
    hours = float(0)
    minutes = float(0)
    seconds = float(0)
    total = float(0)
    if len(rest) > 0:
        if "d" in rest:
            spl = rest.split("d")
            days = float(spl[0])
            rest = str(spl[1])
        if "h" in rest:
            spl = rest.split("h")
            hours = float(spl[0])
            rest = str(spl[1])
        if "m" in rest:
            spl = rest.split("m")
            minutes = float(spl[0])
            rest = str(spl[1])
        if "s" in rest:
            spl = rest.split("s")
            seconds = float(spl[0])
            rest = str(spl[1])

    total = days*86400 + hours*3600 + minutes*60 + seconds
    return total 

##############
### STATUS ###
##############
def parse_status_finished(lines):
    search, found = search_string("JOB DONE", lines, typ="last")
    return found

def parse_opt_status(lines):
    """Returns the latest explicit BFGS outcome, or 'not finished' if none is printed."""
    # 1) Locate convergence, step exhaustion and optimizer failure messages
    converged_line, found_converged = search_string('bfgs converged in', lines, typ='last')
    exhausted_line, found_exhausted = search_string('The maximum number of steps has been reached', lines, typ='last')
    stuck_line,     found_stuck     = search_string('history already reset at previous step:', lines, typ='last')
    if not found_converged: converged_line = -1
    if not found_exhausted: exhausted_line = -1
    if not found_stuck:     stuck_line     = -1

    # 2) Return the outcome of the last message in the file
    if converged_line > max(exhausted_line, stuck_line): return 'finished'
    if exhausted_line > stuck_line:                     return 'exhausted'
    if found_stuck:                                     return 'stucked'
    return 'not finished'

def parse_scf_status(lines):
    """Returns the last explicit SCF outcome, or None if it was never printed."""
    for line in reversed(lines):
        record = line.lstrip()
        if record.startswith(_SCF_CONVERGED): return True
        if record.startswith(_SCF_FAILED): return False
    return None

def parse_coord_status(lines):
    linenum1, found1 = search_string("ATOMIC_POSITIONS"   , lines, typ="last")
    linenum2, found2 = search_string("output data",   lines, typ="last")
    if found1 and found2:                 return True
    else:                                 return False

def parse_timelimit_status(lines: list, debug: int=0):
    linenum, found = search_string("Maximum CPU time exceeded", lines, typ="last")
    if found:                             return True
    else:                                 return False

def parse_volume_from_step(lines, debug: int=0):
    string = "unit-cell volume"
    linenum, found = search_string(string, lines, typ="first")
    if found:
        if   len(lines[linenum].split()) == 10: val = float(lines[linenum].split()[4])
        elif len(lines[linenum].split()) == 5:  val = float(lines[linenum].split()[3])
        else: print(len(lines[linenum].split()), "as length for volume line")
    else: val = None 
    return val

def parse_density_from_step(lines, debug: int=0):
    string = "density ="
    linenum, found = search_string(string, lines, typ="first")
    if found: val = float(lines[linenum].split()[2])
    else:     val = None
    return val

def parse_cell_parameters(lines, debug: int=0):
    import numpy as np
    string = "CELL_PARAMETERS (angstrom)"
    linenum, found = search_string(string, lines, typ="last")
    if not found: return None, None
    try: cellvec = np.array([line.split()[:3] for line in lines[linenum+1:linenum+4]], dtype=float)
    except ValueError: return None, None
    if cellvec.shape != (3,3) or not np.isfinite(cellvec).all() or np.linalg.det(cellvec) == 0: return None, None
    return cellvec, cellvec_2_cellparam(cellvec)

def parse_cell_vectors(lines, debug: int=0):
    """Returns Cartesian lattice vectors in Å, celldm values when available, and cell lengths and angles."""
    import numpy as np
    axes, found = search_string('crystal axes:', lines, typ='last')
    if not found: return None, None, None
    lengths, has_lengths = search_string('celldm(1)', lines, typ='last')
    angles, has_angles   = search_string('celldm(4)', lines, typ='last')
    celldim = None
    try:
        if has_lengths:
            dimensions = [float(field.split()[0])*bohr2angs for field in lines[lengths].split('=')[1:]]
            alat = dimensions[0]
            if has_angles: celldim = dimensions + [float(field.split()[0])*bohr2angs for field in lines[angles].split('=')[1:]]
        else:
            size, found = search_string('lattice parameter (alat)', lines, typ='last')
            if not found: return None, None, None
            alat = float(lines[size].split('=',1)[1].split()[0])*bohr2angs

        vectors = [line.split('=',1)[1].strip().strip('()').split() for line in lines[axes+1:axes+4]]
        cellvec = np.array(vectors, dtype=float)*alat
    except (ValueError, IndexError): return None, None, None
    if cellvec.shape != (3,3) or alat <= 0 or not np.isfinite(cellvec).all() or np.linalg.det(cellvec) == 0: return None, None, None
    return cellvec, celldim, cellvec_2_cellparam(cellvec)
