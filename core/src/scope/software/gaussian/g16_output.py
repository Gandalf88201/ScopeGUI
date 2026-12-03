import scope.constants 
from   scope import __version__
from   scope.parse_general import search_string
from   scope.read_write import read_lines_file
from   scope.software.gaussian.g16_parse import * 

class G16_output(object):
    """
    Parses and stores information extracted from a Gaussian output file.

    Attributes:
        _computation (object):          Parent computation, when available.
        lines (list):                   Raw output lines.
        comp_type (str):                Computation type.
        requisites (list):              Output sections required for a valid result.

    Methods:
        set_comp_type():                Sets the computation type manually.
        get_requisites():               Defines required parsed sections.
        get_last_complete_block():      Retrieves the latest valid block.
        get_last_geometry():            Extracts the latest geometry.
        get_MO_energies_last_complete_block(): Extracts the latest MO energies.
        get_status_finished():          Checks whether the run finished.
    """
    def __init__(self, lines: list, computation: object=None, comp_type: str=None):
        self.version          = __version__
        self._computation     = computation
        self.lines            = lines
        if computation is not None:
            if hasattr(computation,"type"):                self.comp_type      = computation.type
            elif hasattr(computation.qc_data,"comp_type"): self.comp_type      = computation.qc_data.comp_type
            self.requisites       = self.get_requisites()
        elif comp_type is not None:
            self.comp_type  = comp_type
            self.requisites = self.get_requisites()
        else: 
            print(f"G16_OUTPUT: output created without Computation.")
            print(f"G16_OUTPUT: Please specify comp_type doing set_comp_type()")
            print(f"G16_OUTPUT: Options are: 'scf', 'opt', 'freq', 'td' and 'tda'")
            #print(f"G16_OUTPUT: Remember that computations with BOTH 'opt' and 'freq' are not yet implemented.")
            self.comp_type  = "unknown"
            self.requisites = []            ### It is dangerous to not specify requities: get_last_complete_block depends on them
        
    def clear_lines(self):
        self.lines          = []
        
    def read_lines(self):
        if hasattr(self,"_computation"): self.lines = read_lines_file(self._computation.out_path)
        else: raise ValueError("G16_OUTPUT: output instance not associated with computation. Can't read lines from output")
        return self.lines

##################
### REQUISITES ###
##################
    def set_comp_type(self,comp_type):
        self.comp_type     = comp_type
        self.requisites    = self.get_requisites()  ## Resets Requisites 

    # Not very useful now, the idea is to define the blocks of data that are needed for every comp_type
    def get_requisites(self):
        if   self.comp_type == 'scf':   self.requisites = ['scf'] 
        elif self.comp_type == 'opt':   self.requisites = ['scf','opt'] 
        elif self.comp_type == 'ts':    self.requisites = ['scf','opt'] 
        elif self.comp_type == 'freq':  self.requisites = ['scf','freq'] 
        elif self.comp_type == 'td' or self.comp_type == 'tda': self.requisites = ['scf']
        #elif self.comp_type == 'opt-freq': self.requities ??   ## Case to be implemented, when opt and freq are run in the same computation
        else: raise ValueError(f"G16_OUTPUT: {self.comp_type=} not recognised.")
        return self.requisites

###############
### STATUS ###
###############
    def get_status_finished(self):
        self.status_finished = parse_status_finished(self.lines)
        return self.status_finished

    def get_optimization_finished(self, debug: int=0):
        self.optimization_finished = parse_opt_status(self.lines)
        return self.optimization_finished

    def get_scf_finished(self, debug: int=0):
        self.scf_finished = parse_scf_status(self.lines)
        return self.scf_finished

    def get_last_block_status(self, debug: int=0):
        """Classifies available results independently of completion and convergence.

        'worked' indicates usable results. For opt/ts, an earlier complete
        SCF/geometry block is sufficient when the final SCF is unfinished.
        'aborted' indicates incomplete output without usable results for the
        calculation type. Explicit SCF failure remains 'no_scf_convergence'.

        get_status_finished() reports termination separately, and
        get_optimization_finished() reports optimization convergence.
        """
        lines_last_opt_block = self.get_lines_last_opt_block()
        if lines_last_opt_block is None: return "aborted"   # When file is empty or killed early
        scf_convergence      = parse_scf_status(lines_last_opt_block)
        coordinates          = parse_coord_status(lines_last_opt_block)
        frequencies          = parse_freq_status(lines_last_opt_block)
        time_limit           = parse_timelimit_status(lines_last_opt_block)

        if debug > 0: print(f"GET_LAST_BLOCK_STATUS: found scf={scf_convergence}, coord={coordinates}, frequencies={frequencies}, timelimit={time_limit}" )

        if   time_limit:                                  self.last_block_status = "time_stopped"
        elif scf_convergence is None:
            self.last_block_status = "aborted"
            # Retains usable optimization results preceding the unfinished SCF.
            if self.comp_type in ['opt','ts'] and self.get_last_complete_block(debug=max(debug-1,0)) is not None:
                self.last_block_status = "worked"
        elif not scf_convergence:                         self.last_block_status = "no_scf_convergence"
        elif scf_convergence:
            if self.comp_type == 'scf' and not coordinates:
                # Gaussian prints single-point coordinates before the electronic iterations.
                labels, _ = self.get_geometry_last_complete_block()
                coordinates = bool(labels)
            if not coordinates and not frequencies:       self.last_block_status = "no_coord"
            else:                                         self.last_block_status = "worked"
        return self.last_block_status

###############
### BLOCKS ###
###############
    def get_last_complete_block(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks(debug=debug)
        found = False
        if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: evaluating with comp_type={self.comp_type}")
        for idx in range(len(self.opt_blocks)-1,-1,-1):
            if not found:
                init_line = self.scf_blocks[idx][0] if self.comp_type == 'scf' else self.opt_blocks[idx][0]
                last_line = self.opt_blocks[idx][1]#+1
                if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: evaluating block {idx}. Between {init_line} and {last_line}")
                block_lines = self.lines[init_line:last_line+1]
                if self.comp_type == 'scf':
                    # The next Gaussian invocation may stop before its first electronic iteration.
                    entry, found_entry = search_string('Entering Gaussian System', block_lines, typ='first')
                    if found_entry: block_lines = block_lines[:entry]
                scf_convergence      = parse_scf_status(block_lines)
                coordinates          = parse_coord_status(block_lines)
                frequencies          = parse_freq_status(block_lines)
                time_limit           = parse_timelimit_status(block_lines)
                if debug > 0: print(f"GET_LAST_COMPLETE_BLOCK: found scf={scf_convergence}, coord={coordinates}, frequencies={frequencies}, timelimit={time_limit}" )

                # Evaluates conditions depending on the requisites of this type of job
                good = True
                if good and time_limit:                                                                     good = False
                if good and 'scf'  in self.requisites and (not scf_convergence or scf_convergence is None): good = False  
                if good and 'opt'  in self.requisites and not coordinates:                                  good = False
                if good and 'freq' in self.requisites and not frequencies:                                  good = False
                if good:
                    found = True
                    self.last_complete_block = block_lines
                    self.geometry_block = block_lines
                    if self.comp_type == 'scf':
                        # The single-point orientation is printed before the first electronic iteration.
                        start = self.scf_blocks[idx-1][1]+1 if idx else 0
                        header = self.lines[start:self.scf_blocks[idx][0]]
                        entry, found_entry = search_string('Entering Gaussian System', header, typ='last')
                        self.geometry_block = header[entry:] if found_entry else header
        if not found:
            print("GET_LAST_COMPLETE_BLOCK: No complete block was found")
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
        if not hasattr(self,"scf_blocks"): self.get_scf_blocks()
        self.opt_blocks = []
        if len(self.scf_blocks) > 0:
            for idx, b in enumerate(self.scf_blocks[:-1]):
                if idx == 0: self.opt_blocks.append([0, self.scf_blocks[idx+1][0]-1])
                else:        self.opt_blocks.append([self.scf_blocks[idx][0], self.scf_blocks[idx+1][0]-1])
            self.opt_blocks.append([self.scf_blocks[-1][0],len(self.lines)-1])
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
        return self.lines[init_line:last_line+1]
    
##############
### GEOMS ###
##############
    def get_all_geometries(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_labels = []
        self.all_coords = []
        if len(self.opt_blocks) > 0:
            for idx, b in enumerate(self.opt_blocks):
                step_labels, step_coords       = parse_geometry_from_step(self.lines[b[0]:b[1]])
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
            if debug > 0: print("GET_LAST_GEOMETRY: Found self.all_labels")
            if len(self.all_labels) > 0 and len(self.all_coords) > 0:
                for idx in range(len(self.all_labels)-1,-1,-1):
                    if self.all_labels[idx] is not None and self.all_coords is not None:
                        if len(self.all_labels[idx]) > 0 and len(self.all_coords) > 0:
                            self.last_labels = self.all_labels[idx]
                            self.last_coords = self.all_coords[idx]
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
                init_line = self.opt_blocks[idx][0]#+1
                last_line = self.opt_blocks[idx][1]#+1
                tmp1, tmp2 = parse_geometry_from_step(self.lines[init_line:last_line])
                if tmp1 is not None and tmp2 is not None and len(tmp1) > 0 and len(tmp2) > 0:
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
        try: tmp1, tmp2 = parse_geometry_from_step(self.geometry_block, debug=debug)
        except (ValueError, KeyError): tmp1, tmp2 = None, None
        if tmp1 and tmp2:
            self.last_labels = tmp1
            self.last_coords = tmp2
        else:
            if debug > 0: print("GET_GEOMETRY_LAST_COMPLETE_BLOCK: geometry is None")
            self.last_labels = None
            self.last_coords = None
        return self.last_labels, self.last_coords

##############
### FORCES ###
##############
    def get_all_forces(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_at_forces = []
        self.all_tot_forces = []
        if len(self.opt_blocks) > 0:
            for idx, b in enumerate(self.opt_blocks):
                step_at_forces = parse_forces_from_step(self.lines[b[0]:b[1]])
                #step_at_forces = parse_forces_from_step(self.lines[b[0]+1:b[1]+1])
                self.all_at_forces.append(step_at_forces)
                if step_at_forces is None and debug > 0: print("GET_ALL_FORCES: error parsing forces between lines", b)
        else:
            if debug > 0: print("GET_ALL_FORCES: empty list of opt_blocks")
            self.all_at_forces = None
        return self.all_at_forces

    def get_last_forces(self, debug: int=0):
        if hasattr(self,"all_at_forces"):
            if len(self.all_at_forces) > 0 and len(self.all_tot_forces) > 0:
                for idx in range(len(self.all_at_forces)-1,-1,-1):
                    if self.all_at_forces[idx] is not None and self.all_tot_forces is not None:
                        self.last_at_forces  = self.all_at_forces[idx]
                self.last_at_forces = None
                return self.last_at_forces
            else:
                if debug > 0: print("GET_LAST_FORCES: No all_forces in list")
                self.last_at_forces = None
                return self.last_at_forces
        else:
            if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
            if len(self.opt_blocks) == 0:
                if debug > 0: print("GET_LAST_FORCES: No opt_blocks in list")
                self.last_at_forces = None
                return self.last_at_forces
            for idx in range(len(self.opt_blocks)-1,-1,-1):
                init_line = self.opt_blocks[idx][0]#+1
                last_line = self.opt_blocks[idx][1]#+1
                tmp1 = parse_forces_from_step(self.lines[init_line:last_line])
                if tmp1 is not None:
                    self.last_at_forces = tmp1
                    return self.last_at_forces
            if debug > 0: print("GET_LAST_FORCES: all forces are None")
            self.last_at_forces = None
            return self.last_at_forces

    def get_forces_last_complete_block(self, debug: int=0):
        if not hasattr(self,"last_complete_block"): self.get_last_complete_block()
        if self.last_complete_block is None: return None
        tmp = parse_forces_from_step(self.last_complete_block)
        if tmp is not None:
            self.last_at_forces = tmp
        else:
            self.last_at_forces = None
        return self.last_at_forces

################
### ENERGIES ###
################
    def get_all_energies(self, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        self.all_energies = []
        if len(self.opt_blocks) > 0:
            for idx, b in enumerate(self.opt_blocks):
                step_energy  = parse_energy_from_step(self.lines[b[0]:b[1]])
                #step_energy  = parse_energy_from_step(self.lines[b[0]+1:b[1]+1])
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
                init_line = self.opt_blocks[idx][0]#+1
                last_line = self.opt_blocks[idx][1]#+1
                tmp = parse_energy_from_step(self.lines[init_line:last_line])
                if tmp is not None:
                    self.last_energy = tmp; return self.last_energy
            if debug > 0: print("GET_LAST_ENERGY: all energies are None")
            self.last_energy = None
            return self.last_energy

    def get_energy_last_complete_block(self, debug: int=0):
        if not hasattr(self,"last_complete_block"): self.get_last_complete_block()
        if self.last_complete_block is None: return None
        tmp = parse_energy_from_step(self.last_complete_block)
        if tmp is not None: self.last_energy = tmp
        else:
            if debug > 0: print("get_energy_last_complete_block: energy is None")
            self.last_energy = None
        return self.last_energy

###################
### MO ENERGIES ###
###################
    def get_MO_energies_last_complete_block(self, debug: int=0):
        if not hasattr(self,"last_complete_block"): self.get_last_complete_block(debug=debug)
        if self.last_complete_block is None: return None
        self.MO_energies = parse_MO_energies_from_step(self.last_complete_block, debug=debug)
        if self.MO_energies is None and debug > 0: print("GET_MO_ENERGIES_LAST_COMPLETE_BLOCK: MO energies are None")
        return self.MO_energies

###################
### FREE ENERGY ###
###################
    def get_free_energy(self, debug: int=0):
        self.free_energy = parse_free_energy(self.lines, debug=debug)
        if self.free_energy is None and debug > 0: print("GET_FREE_ENERGY: free energy is None")
        return self.free_energy

#########################
### FREQUENCIES & VNM ###
#########################

    def get_vnms(self, witheigen: bool=False, debug: int=0):
        if not hasattr(self,"opt_blocks"): self.get_opt_blocks()
        if len(self.opt_blocks) == 0: return None
        for idx in range(len(self.opt_blocks)-1,-1,-1):
            init_line = self.opt_blocks[idx][0]
            last_line = self.opt_blocks[idx][1]
            ## After June 2025, I force frequencies in Gaussian to be computed with freq=hpmodes. 
            ## As a result, two parsing routines are needed.
            tmp = parse_hp_vnms_from_step(self.lines[init_line:last_line], witheigen=witheigen, debug=debug)
            if tmp is None: tmp = parse_vnms_from_step(self.lines[init_line:last_line], witheigen=witheigen, debug=debug)
            if tmp is not None:    
                self.vnms = tmp; return self.vnms
            else: 
                if debug > 0: print("G16_OUTPUT.GET_VNMS: vnms is None")
        self.vnms = None
        return self.vnms

################
### TD / TDA ###
################
    def get_exc_states(self, nstates: int=10, debug: int=0):
        self.exc_states = parse_exc_states(self.lines, nstates=nstates, debug=debug)
        if self.exc_states is None: print("G16_OUTPUT.GET_EXC_STATES: WARNING! excited states are None")
        return self.exc_states

############
### TIME ###
############
    def get_elapsed_time(self, typ='last', debug: int=0):
        line_elapsed, found_elapsed   = search_string("Elapsed time:", self.lines, typ=typ)
        if found_elapsed:
            elapsed_time_list = self.lines[line_elapsed].split()[2:]
            self.elapsed_time = G16_time_to_sec(elapsed_time_list)
        else: self.elapsed_time = float(0)
        return self.elapsed_time        

    def get_cpu_time(self, typ='last', debug: int=0):
        line_elapsed, found_elapsed   = search_string("Job cpu time:", self.lines, typ=typ)
        if found_elapsed:
            elapsed_time_list = self.lines[line_elapsed].split()[3:]
            self.cpu_time = G16_time_to_sec(elapsed_time_list)
        else: self.cpu_time = float(0)
        return self.cpu_time        
    
#############
### PRINT ###
#############
    def __repr__(self):
        to_print  = f'---------------------------------------------------\n'
        to_print += f'          SCOPE Gaussian16 OUTPUT CLASS            \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Num of Lines     = {len(self.lines)}\n'
        to_print += f' Computation Type = {self.comp_type}\n'
        to_print += f' Requisites       = {self.requisites}\n'
        if hasattr(self,"last_block_status"):  to_print += f' Last Block Status = {self.last_block_status}\n'
        if hasattr(self,"scf_blocks"):   to_print += f' #SCF Blocks       = {len(self.scf_blocks)}\n'
        if hasattr(self,"opt_blocks"):   to_print += f' #OPT Blocks       = {len(self.opt_blocks)}\n'
        if hasattr(self,"all_coords"):   to_print += f' #Coordinates      = {len(self.all_coords)}\n'
        if hasattr(self,"all_energies"): to_print += f' #Energies         = {len(self.all_energies)}\n'
        if hasattr(self,"last_energy"):  to_print += f' Last Energy       = {self.last_energy}\n'
        if hasattr(self,"elapsed_time"): to_print += f' Elapsed Time      = {self.elapsed_time}\n'
        if hasattr(self,"frequencies"):  
            if self.frequencies is not None: to_print += f' 1st Frequency     = {self.frequencies[0]}\n'
        to_print += f'---------------------------------------------------\n'
        return to_print
