from math                    import log
from scope.read_write        import read_lines_file
from scope                   import __version__
from scope.software.quantum_espresso.qe_parse  import *

class QE_output(object):
    """
    Parses and stores information extracted from a Quantum Espresso output file.

    Attributes:
        _computation (object):          Parent computation, when available.
        lines (list):                   Raw output lines.
        comp_type (str):                Computation type.
        requisites (list):              Output sections required for a valid result.

    Methods:
        set_comp_type():                Sets or infers the computation type.
        get_requisites():               Defines required parsed sections.
        assess_scf_convergence():       Classifies the final SCF convergence trend.
        get_last_complete_block():      Retrieves the latest valid block.
        get_energy_forces_block():      Selects the SCF output used to read energy and forces.
        get_last_geometry():            Extracts the latest geometry.
        get_status_finished():          Checks whether the run finished.
    """
    def __init__(self, lines: list, computation: object=None):
        self.version        = __version__
        self._computation   = computation
        self.lines          = lines
        self.set_comp_type()
        self.get_requisites()

    def clear_lines(self):
        self.lines          = []
        
    def read_lines(self):
        if hasattr(self,"_computation"): self.lines = read_lines_file(self._computation.out_path)
        
    def set_comp_type(self, comp_type: str=None):
        if comp_type is not None:
            self.comp_type = comp_type
        else:
            if self._computation is not None:
                if hasattr(self._computation,"type"):                self.comp_type        = self._computation.type
                elif hasattr(self._computation,"qc_data"):
                    if hasattr(self._computation.qc_data,"comp_type"): self.comp_type      = self._computation.qc_data.comp_type
                else:                                          self.comp_type        = "unknown"
            else:                                              self.comp_type        = "unknown"
        return self.comp_type

##################
### REQUISITES ###
##################
    # Not very useful now, the idea is to define the blocks of data that are needed for every comp_type
    def get_requisites(self):
        if   self.comp_type == 'scf':       self.requisites = ['scf'] 
        elif self.comp_type == 'relax':     self.requisites = ['scf','opt'] 
        elif self.comp_type == 'vc-relax':  self.requisites = ['scf','opt'] 
        else: raise ValueError(f"QE_OUTPUT: {self.comp_type=} not recognised.")
        return self.requisites

###############
### STATUS ###
###############
    def get_status_finished(self):
        self.status_finished = parse_status_finished(self.lines)
        return self.status_finished

    def get_optimization_finished(self, debug: int=0):
        self.optimization_status = parse_opt_status(self.lines)
        self.optimization_finished = self.optimization_status == 'finished' and self.get_scf_finished() is True and self.get_energy_forces_block(debug=max(debug - 1,0)) is not None
        return self.optimization_finished

    def get_scf_finished(self, debug: int=0):
        self.scf_finished = parse_scf_status(self.lines)
        return self.scf_finished

    def assess_scf_convergence(self, debug: int=0) -> str:
        """Returns the convergence behavior of the final QE SCF cycle."""
        lines      = self.get_lines_last_scf_block(debug=debug)
        accuracies = [] if lines is None else [value for value in parse_scf_accuracies_from_step(lines, debug=debug) if value > 0]
        if len(accuracies) < 10: return "unknown"

        # Fits exponential convergence to the last 30 SCF cycles
        accuracies = accuracies[-30:]
        xvalues    = list(range(len(accuracies)))
        yvalues    = [log(value) for value in accuracies]
        xmean      = sum(xvalues) / len(xvalues)
        ymean      = sum(yvalues) / len(yvalues)
        sxx        = sum((value - xmean) ** 2 for value in xvalues)
        syy        = sum((value - ymean) ** 2 for value in yvalues)
        slope      = sum((xvalue - xmean) * (yvalue - ymean) for xvalue, yvalue in zip(xvalues,yvalues)) / sxx
        intercept  = ymean - slope * xmean
        residual   = sum((yvalue - (intercept + slope * xvalue)) ** 2 for xvalue, yvalue in zip(xvalues,yvalues))
        r_squared  = max(0.0,1.0 - residual / syy) if syy > 0 else 0.0
        behavior   = "slow" if slope < 0 and r_squared >= 0.7 else "oscillating"

        if debug > 0: print(f"QE_OUTPUT.ASSESS_SCF_CONVERGENCE: behavior={behavior}, iterations={len(accuracies)}, slope={slope}, r_squared={r_squared}")
        return behavior

    def get_last_block_status(self, debug: int=0):
        """Classifies available results independently of completion and convergence.

        'worked' indicates usable results. For relax/vc-relax, an earlier
        complete SCF/geometry block is sufficient when the final SCF is
        unfinished. 'aborted' indicates incomplete output without usable
        results for the calculation type. Explicit SCF failure remains
        'no_scf_convergence'; other recognized stop conditions retain their
        specific statuses.

        get_status_finished() reports termination separately, and
        get_optimization_finished() reports optimization convergence.
        """
        lines_last_opt_block = self.get_lines_last_opt_block()
        if lines_last_opt_block is None: return "aborted"   # When file is empty or killed early
        scf_convergence      = parse_scf_status(lines_last_opt_block)
        coordinates          = parse_coord_status(lines_last_opt_block)
        time_limit           = parse_timelimit_status(lines_last_opt_block)

        if   time_limit:              self.last_block_status = "time_stopped"
        elif scf_convergence is None:
            self.last_block_status = "aborted"
            # Retains usable optimization results preceding the unfinished SCF.
            if self.comp_type in ['relax','vc-relax'] and self.get_last_complete_block(debug=max(debug-1,0)) is not None:
                self.last_block_status = "worked"
        elif not scf_convergence:     self.last_block_status = "no_scf_convergence"
        elif scf_convergence: 
            if not coordinates and self.comp_type != 'scf':
                self.get_energy_forces_block(debug=max(debug - 1,0))
                coordinates = self.uses_final_scf
            optimization_status = parse_opt_status(self.lines)
            if not coordinates and self.comp_type != 'scf': self.last_block_status = "no_coord"
            elif optimization_status in ['exhausted','stucked']: self.last_block_status = optimization_status
            else: self.last_block_status = "worked"
        return self.last_block_status

###############
### BLOCKS ###
###############
    def get_energy_forces_block(self, debug: int=0):
        """Returns the output lines used to read energy and atomic forces.

        After vc-relax, QE may recalculate them with a plane-wave basis built
        for the optimized cell. Selects that final SCF when present; returns None
        if it did not complete and converge. Atomic coordinates are read separately.
        """
        if hasattr(self, 'energy_forces_block'): return self.energy_forces_block
        self.uses_final_scf = False

        # 1) Locate the optional SCF calculation performed after cell optimization
        linenum, found = search_string('scf calculation at the relaxed structure', self.lines, typ='last')
        if not found:
            self.energy_forces_block = self.get_last_complete_block(debug=max(debug - 1,0))
            return self.energy_forces_block

        # 2) Check that the final SCF completed and produced a converged energy
        lines = self.lines[linenum:]
        _, ended  = parse_end_scf(lines)
        converged = parse_scf_status(lines)
        timed_out = parse_timelimit_status(lines)
        energy    = parse_energy_from_step(lines)
        self.energy_forces_block = None
        if ended and converged is True and not timed_out and energy is not None:
            self.energy_forces_block = lines
            self.uses_final_scf = True
        return self.energy_forces_block

    def get_last_complete_block(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks(debug=debug)
        found = False
        if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: evaluating with comp_type={self.comp_type}")
        for idx in range(len(self.opt_blocks)-1,-1,-1):
            if not found:
                init_line = self.scf_blocks[idx][0]+1 if self.comp_type == 'scf' else self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: evaluating block {idx}. Between {init_line} and {last_line}")
                block_lines = self.lines[init_line:last_line]
                if self.comp_type == 'scf':
                    # The next pw.x invocation may stop before its first electronic iteration.
                    entry, found_entry = search_string('Program PWSCF', block_lines, typ='first')
                    if found_entry: block_lines = block_lines[:entry]
                scf_convergence      = parse_scf_status(block_lines)
                coordinates          = parse_coord_status(block_lines)
                time_limit           = parse_timelimit_status(block_lines)
                if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: found scf={scf_convergence}, coord={coordinates}, timelimit={time_limit}" )

                # Evaluates conditions depending on the requisites of this type of job
                good = True
                if good and time_limit:                                                                     good = False
                if good and 'scf'  in self.requisites and (not scf_convergence or scf_convergence is None): good = False  
                if good and 'opt'  in self.requisites and not coordinates:                                  good = False
                if good:
                    found = True
                    self.last_complete_block = block_lines
                    self.geometry_block = block_lines
                    if self.comp_type == 'scf':
                        # QE prints the sites and lattice in the header of each pw.x run.
                        end = self.scf_blocks[idx][0]
                        start, found_start = search_string('Program PWSCF', self.lines[:end], typ='last')
                        self.geometry_block = self.lines[start:end] if found_start else self.lines[:end]
 
                # OLD WAY
#                if 'scf' in self.comp_type:
#                    if not time_limit and scf_convergence:
#                        self.last_complete_block = block_lines
#                        found = True
#                else:
#                    if not time_limit and scf_convergence and coordinates:
#                        self.last_complete_block = block_lines
#                        found = True
        if not found: 
            if debug > 0: print("GET_LAST_COMPLETE_BLOCK: No complete block was found")
            self.last_complete_block = None
            self.geometry_block = None
        return self.last_complete_block
            
    def get_scf_blocks(self, debug: int=0):
        start_SCF, found1  = parse_start_scf(self.lines)
        end_SCF, found2    = parse_end_scf(self.lines)
        self.scf_blocks = []
        for start, stop in zip(start_SCF, start_SCF[1:]+[len(self.lines)]):
            # A restarted SCF can print a second start before the first one finishes.
            end = next((line for line in end_SCF if start < line < stop), None)
            if end is not None: self.scf_blocks.append([start,end])
            elif stop == len(self.lines):
                if debug > 0: print(f"SCF step starting at line {start} is not finished")
                self.scf_blocks.append([start,stop])
        return self.scf_blocks
    
    def get_opt_blocks(self, debug: int=0):
        if not hasattr(self,"scf_blocks"): self.get_scf_blocks(debug=debug)
        self.opt_blocks = []
        if len(self.scf_blocks) > 0: 
            for idx, b in enumerate(self.scf_blocks[:-1]):
                if idx == 0: self.opt_blocks.append([0, self.scf_blocks[idx+1][0]])
                else:        self.opt_blocks.append([self.scf_blocks[idx][0], self.scf_blocks[idx+1][0]])
            self.opt_blocks.append([self.scf_blocks[-1][0],len(self.lines)]) 
        return self.opt_blocks
    
    def get_lines_last_scf_block(self, debug: int=0):
        if not hasattr(self,"scf_blocks"): self.get_scf_blocks()
        if len(self.scf_blocks) == 0: return None
        init_line = self.scf_blocks[-1][0]
        last_line = self.scf_blocks[-1][1]
        return self.lines[init_line:last_line]

    def get_lines_last_opt_block(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        if len(self.opt_blocks) == 0: return None
        init_line = self.opt_blocks[-1][0]
        last_line = self.opt_blocks[-1][1]
        return self.lines[init_line:last_line]

##############
### GEOMS ###
##############
    def get_all_geometries(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_labels = []
        self.all_coords = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                step_labels, step_coords       = parse_geometry_from_step(self.lines[b[0]+1:b[1]+1])    
                self.all_labels.append(step_labels)
                self.all_coords.append(step_coords)
                if (step_labels is None or step_coords is None) and debug > 0: print("GET_ALL_GEOMETRIES: error parsing geometry between lines", b) 
        else:
            if debug > 0: print("GET_ALL_GEOMETRIES: empty list of opt_blocks")
            self.all_labels = None
            self.all_coords = None
        return self.all_labels, self.all_coords

    def get_last_geometry(self, debug: int=0):
        if hasattr(self,"all_labels"):
            if len(self.all_labels) > 0 and len(self.all_coords) > 0:
                for idx in range(len(self.all_labels)-1,-1,-1):
                    if self.all_labels[idx] is not None and self.all_coords is not None:
                        self.last_labels = self.all_labels[idx]
                        self.last_coords = self.all_coords[idx]
                self.last_labels = None
                self.last_coords = None
                return self.last_labels, self.last_coords
            else:
                if debug > 0: print("GET_LAST_GEOMETRY: No geometries in list")
                self.last_labels = None
                self.last_coords = None
                return self.last_labels, self.last_coords
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0:
                if debug > 0: print("GET_LAST_GEOMETRY: No geometries in list")
                self.last_labels = None
                self.last_coords = None
                return self.last_labels, self.last_coords
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp1, tmp2 = parse_geometry_from_step(self.lines[init_line:last_line])
                if tmp1 is not None and tmp2 is not None:
                    self.last_labels = tmp1
                    self.last_coords = tmp2
                    return self.last_labels, self.last_coords
            if debug > 0: print("GET_LAST_GEOMETRY: all geometries are None")
            self.last_labels = None
            self.last_coords = None
            return self.last_labels, self.last_coords

    def get_geometry_last_complete_block(self, debug: int=0):
        if not hasattr(self,"geometry_block"): self.get_last_complete_block()
        if self.geometry_block is None: return None, None
        tmp1, tmp2 = parse_geometry_from_step(self.geometry_block, debug=debug)
        if tmp1 is not None and tmp2 is not None:
            self.last_labels = tmp1
            self.last_coords = tmp2
        else:
            if debug > 0: print("GET_GEOMETRY_LAST_COMPLETE_BLOCK: geometry is None")
            self.last_labels = None
            self.last_coords = None
        return self.last_labels, self.last_coords

###################
### CELL PARAMS ###
###################
    def get_all_cell_vectors(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_cellvec = []
        self.all_celldim = []
        self.all_cellparam = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                #step_cell_vec  = parse_cell_vectors(self.lines[b[0]+1:b[1]+1])
                step_cellvec, step_celldim, step_cellparam  = parse_cell_vectors(self.lines[b[0]+1:b[1]+1])
                if step_cellvec is None:
                    step_cellvec, step_cellparam = parse_cell_parameters(self.lines[b[0]+1:b[1]+1])
                    step_celldim = None     ## I'm not sure I can get celldim from cellparameters
                self.all_cellvec.append(step_cellvec)
                self.all_celldim.append(step_celldim)
                self.all_cellparam.append(step_cellparam)
                if step_cellvec is None and debug > 0: print("GET_ALL_CELL_PARAM: error parsing cell_parameters between lines", b)
        else:
            if debug > 0: print("GET_ALL_CELL_PARAM: empty list of opt_blocks")
            self.all_cellvec = None
            self.all_celldim = None
            self.all_cellparam = None
        return self.all_cellvec, self.all_celldim, self.all_cellparam

    def get_last_cell_vectors(self, debug: int=0):
        if hasattr(self,"all_cellvec"):
            if len(self.all_cellvec) > 0:
                for idx in range(len(self.all_cellvec)-1,-1,-1): 
                    if self.all_cellvec[idx] is not None:
                        self.last_cellvec = self.all_cellvec[idx]
                        self.last_celldim = self.all_celldim[idx]
                        self.last_cellparam = self.all_cellparam[idx]
                        return self.last_cellvec, self.last_celldim, self.last_cellparam
                self.last_cellvec = None
                self.last_celldim = None
                self.last_cellparam = None
                return self.last_cellvec, self.last_celldim, self.last_cellparam
            else:
                if debug > 0: print("GET_LAST_CELL_VECTORS: No cellvectors in list")
                self.last_cellvec = None
                self.last_celldim = None
                self.last_cellparam = None
                return self.last_cellvec, self.last_celldim, self.last_cellparam
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0:
                if debug > 0: print("GET_LAST_CELL_VECTORS: No opt_blocks in list")
                self.last_cellvec = None
                self.last_celldim = None
                self.last_cellparam = None
                return self.last_cellvec, self.last_celldim, self.last_cellparam
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp1, tmp2, tmp3 = parse_cell_vectors(self.lines[init_line:last_line])
                if tmp1 is None:
                    tmp1, tmp3 = parse_cell_parameters(self.lines[init_line:last_line])
                    tmp2 = None # I'm not sure I can get celldim from cellparameters
                if tmp1 is not None:
                    self.last_cellvec = tmp1 
                    self.last_celldim = tmp2 
                    self.last_cellparam = tmp3 
                    return self.last_cellvec, self.last_celldim, self.last_cellparam
            if debug > 0: print("GET_LAST_CELL_VECTORS: all cell vectors are None")
            self.last_cellvec = None
            self.last_celldim = None
            self.last_cellparam = None
            return self.last_cellvec, self.last_celldim, self.last_cellparam

    def get_cell_vectors_last_complete_block(self, debug: int=0):
        if not hasattr(self,"geometry_block"): self.get_last_complete_block()
        if self.geometry_block is None: return None, None, None
        # The ionic cell card gives more digits than the crystal axes. Any accompanying
        # celldm values for that cell are printed in the summary following the card.
        card, found = search_string('CELL_PARAMETERS (angstrom)', self.geometry_block, typ='last')
        lines = self.geometry_block[card:] if found else self.geometry_block
        self.last_cellvec, self.last_celldim, self.last_cellparam = parse_cell_vectors(lines)
        if found:
            cell, params = parse_cell_parameters(lines)
            if cell is not None: self.last_cellvec, self.last_cellparam = cell, params
        if debug > 0 and self.last_cellvec is None: print("get_cell_vectors_last_complete_block: cell vector is None")
        return self.last_cellvec, self.last_celldim, self.last_cellparam

##############
### VOLUME ###
##############
    def get_all_volumes(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_volumes = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                step_volume  = parse_volume_from_step(self.lines[b[0]+1:b[1]+1])
                self.all_volumes.append(step_volume)
                if step_volume is None and debug > 0: print("GET_ALL_VOLUMES: error parsing volume between lines", b) 
        else:
            if debug > 0: print("GET_ALL_VOLUMES: empty list of opt_blocks")
            self.all_volumes = None
        return self.all_volumes

    def get_last_volume(self, debug: int=0):
        if hasattr(self,"all_volumes"): 
            if len(self.all_volumes) > 0: 
                for v in self.all_volumes[-1::-1]:
                    if v is not None:
                        self.last_volume = v
                        return self.last_volume
                self.last_volume = None
                return self.last_volume
            else: 
                if debug > 0: print("GET_LAST_VOLUME: No all_volumes in list")
                self.last_volume = None
                return self.last_volume
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0: 
                if debug > 0: print("GET_LAST_VOLUME: No opt_blocks in list")
                self.last_volume = None
                return self.last_volume
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp = parse_volume_from_step(self.lines[init_line:last_line])
                if tmp is not None:
                    self.last_volume = tmp; return self.last_volume
            if debug > 0: print("GET_LAST_VOLUME: all volumes are None")
            self.last_volume = None
            return self.last_volume

    def get_volume_last_complete_block(self, debug: int=0):
        if not hasattr(self,"last_complete_block"): self.get_last_complete_block()
        if self.last_complete_block is None: return None
        tmp = parse_volume_from_step(self.last_complete_block)
        if tmp is not None: self.last_volume = tmp
        else:
            if debug > 0: print("get_volume_last_complete_block: volume is None")
            self.last_volume = None
        return self.last_volume

###############
### DENSITY ###
###############
    def get_all_densities(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_densities = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                step_density  = parse_density_from_step(self.lines[b[0]+1:b[1]+1])
                self.all_densities.append(step_density)
                if step_density is None and debug > 0: print("GET_ALL_VOLUMES: error parsing density between lines", b) 
        else:
            if debug > 0: print("GET_ALL_DENSITIES: empty list of opt_blocks")
            self.all_densities = None
        return self.all_densities

    def get_last_density(self, debug: int=0):
        if hasattr(self,"all_densities"):
            if len(self.all_densities) > 0:
                for d in self.all_densities[-1::-1]:
                    if d is not None:
                        self.last_density = d; return self.last_density
                self.last_density = None 
                return self.last_density
            else:
                if debug > 0: print("GET_LAST_DENSITY: No all_densities in list")
                self.last_density = None 
                return self.last_density
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0:
                if debug > 0: print("GET_LAST_DENSITY: No opt_blocks in list")
                self.last_density = None 
                return self.last_density
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp = parse_density_from_step(self.lines[init_line:last_line])
                if tmp is not None:
                    self.last_density = tmp; return self.last_density
            if debug > 0: print("GET_LAST_DENSITY: all densities are None")
            self.last_density = None 
            return self.last_density

    def get_density_last_complete_block(self, debug: int=0):
        if not hasattr(self,"last_complete_block"): self.get_last_complete_block()
        if self.last_complete_block is None: return None
        tmp = parse_density_from_step(self.last_complete_block)
        if tmp is not None: self.last_density = tmp
        else:
            if debug > 0: print("get_density_last_complete_block: density is None")
            self.last_density = None
        return self.last_density

##############
### FORCES ###
##############
    def get_all_forces(self, with_total: bool=False, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_at_forces = []
        self.all_tot_forces = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                step_at_forces = parse_forces_from_step(self.lines[b[0]+1:b[1]+1])
                step_tot_force = parse_total_force_from_step(self.lines[b[0]+1:b[1]+1])
                self.all_at_forces.append(step_at_forces)
                self.all_tot_forces.append(step_tot_force)
                if (step_at_forces is None or step_tot_force is None) and debug > 0: print("GET_ALL_FORCES: error parsing forces between lines", b) 
        else:
            if debug > 0: print("GET_ALL_FORCES: empty list of opt_blocks")
            self.all_at_forces = None
            self.all_tot_forces = None
        if with_total: return self.all_at_forces, self.all_tot_forces
        else:          return self.all_at_forces

    def get_last_forces(self, with_total: bool=False, debug: int=0):
        if hasattr(self,"all_at_forces"): 
            if len(self.all_at_forces) > 0 and len(self.all_tot_forces) > 0:  
                for idx in range(len(self.all_at_forces)-1,-1,-1): 
                    if self.all_at_forces[idx] is not None and self.all_tot_forces is not None: 
                        self.last_at_forces  = self.all_at_forces[idx]
                        self.last_tot_forces = self.all_tot_forces[idx]
                self.last_at_forces = None 
                self.last_tot_forces = None 
                if with_total: return self.last_at_forces, self.last_tot_forces 
                else:          return self.last_at_forces
            else: 
                if debug > 0: print("GET_LAST_FORCES: No all_forces in list")
                self.last_at_forces = None 
                self.last_tot_forces = None 
                if with_total: return self.last_at_forces, self.last_tot_forces 
                else:          return self.last_at_forces
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0: 
                if debug > 0: print("GET_LAST_FORCES: No opt_blocks in list")
                self.last_at_forces = None 
                self.last_tot_forces = None 
                return self.last_at_forces, self.last_tot_forces 
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp1 = parse_forces_from_step(self.lines[init_line:last_line])
                tmp2 = parse_total_force_from_step(self.lines[init_line:last_line])
                if tmp1 is not None and tmp2 is not None:
                    self.last_at_forces = tmp1 
                    self.last_tot_force = tmp2 
                    if with_total: return self.last_at_forces, self.last_tot_forces 
                    else:          return self.last_at_forces
            if debug > 0: print("GET_LAST_FORCES: all forces are None")
            self.last_at_forces = None 
            self.last_tot_forces = None 
            if with_total: return self.last_at_forces, self.last_tot_forces 
            else:          return self.last_at_forces

    def get_forces_last_complete_block(self, with_total: bool=False, debug: int=0):
        """Returns atomic forces in Ry/Bohr, or None when unavailable.

        For vc-relax, include the final SCF performed with the optimized cell.
        with_total also returns QE's printed total force.
        """
        block = self.get_energy_forces_block(debug=max(debug - 1,0))
        if block is None: return (None, None) if with_total else None
        tmp1 = parse_forces_from_step(block)
        tmp2 = parse_total_force_from_step(block)
        if tmp1 is not None and tmp2 is not None:
            self.last_at_forces = tmp1 
            self.last_tot_forces = tmp2
        else:
            if debug > 0: print("get_forces_last_complete_block: forces are None")
            self.last_at_forces = None
            self.last_tot_forces = None
        if with_total: return self.last_at_forces, self.last_tot_forces 
        else:          return self.last_at_forces
            
################
### ENERGIES ###
################
    def get_all_energies(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_energies = []
        if len(self.opt_blocks) > 0: 
            for idx, b in enumerate(self.opt_blocks):
                step_energy  = parse_energy_from_step(self.lines[b[0]+1:b[1]+1])
                self.all_energies.append(step_energy)
                if step_energy is None and debug > 0: print("GET_ALL_ENERGIES: error parsing energy between lines", b) 
        else:
            if debug > 0: print("GET_ALL_ENERGIES: empty list of opt_blocks")
            self.all_energies = None
        return self.all_energies

    def get_last_energy(self, debug: int=0):
        if hasattr(self,"all_energies"): 
            if len(self.all_energies) > 0: 
                for e in self.all_energies[-1::-1]:
                    if e is not None:
                        self.last_energy = e; return self.last_energy
                self.last_energy = None
                return self.last_energy
            else: 
                if debug > 0: print("GET_LAST_ENERGY: No all_energies in list")
                self.last_energy = None
                return self.last_energy
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0: 
                if debug > 0: print("GET_LAST_ENERGY: No opt_blocks in list")
                self.last_energy = None
                return self.last_energy
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]+1
                last_line = self.opt_blocks[idx][1]+1
                tmp = parse_energy_from_step(self.lines[init_line:last_line])
                if tmp is not None:
                    self.last_energy = tmp; return self.last_energy
            if debug > 0: print("GET_LAST_ENERGY: all energies are None")
            self.last_energy = None
            return self.last_energy

    def get_energy_last_complete_block(self, debug: int=0):
        """Returns energy in Hartree, or None when unavailable.

        For vc-relax, include the final SCF performed with the optimized cell.
        """
        block = self.get_energy_forces_block(debug=max(debug - 1,0))
        if block is None: return None
        ## If Makov Payne Energy has been requested, it is taken
        tmp = parse_makov_from_step(block)
        if tmp is None: 
            tmp = parse_energy_from_step(block)
        if tmp is not None: 
            self.last_energy = tmp
        else:
            if debug > 0: print("get_energy_last_complete_block: energy is None")
            self.last_energy = None
        return self.last_energy

############
### TIME ###
############
    def get_elapsed_time(self, debug: int=0):
        self.elapsed_time = parse_elapsed_time(self.lines)
        return self.elapsed_time        

    def get_cpu_time(self, debug: int=0):
        self.cpu_time = parse_cpu_time(self.lines)
        return self.cpu_time        
    
#############
### PRINT ###
#############
    def __repr__(self):
        to_print  = f'---------------------------------------------------\n'
        to_print += f'          SCOPE QEspresso OUTPUT CLASS             \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Num of Lines     = {len(self.lines)}\n'
        to_print += f' Computation Type = {self.comp_type}\n'
        to_print += f' Requisites       = {self.requisites}\n'
        if hasattr(self,"last_block_status"):  to_print += f' Last Block Status = {self.last_block_status}\n'
        if hasattr(self,"scf_blocks"):    to_print += f' #SCF Blocks       = {len(self.scf_blocks)}\n'
        if hasattr(self,"opt_blocks"):    to_print += f' #OPT Blocks       = {len(self.opt_blocks)}\n'
        if hasattr(self,"all_coords"):    to_print += f' #Coordinates      = {len(self.all_coords)}\n'
        if hasattr(self,"all_energies"):  to_print += f' #Energies         = {len(self.all_energies)}\n'
        if hasattr(self,"last_energy"):   to_print += f' Last Energy       = {self.last_energy}\n'
        if hasattr(self,"last_volume"):   to_print += f' Last Volume       = {self.last_volume}\n'
        if hasattr(self,"last_density"):  to_print += f' Last Density      = {self.last_density}\n'
        if hasattr(self,"elapsed_time"):  to_print += f' Elapsed Time      = {self.elapsed_time}\n'
        to_print += f'---------------------------------------------------\n'
        return to_print
