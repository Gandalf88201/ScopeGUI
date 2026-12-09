import os
from copy import deepcopy
from datetime import datetime
from scope.classes_environment        import * 
from scope.classes_state              import State, find_state
from scope.operations.dicts_and_lists import where_in_array
from scope.register_data              import reg_general, reg_optimization, reg_frequencies, reg_energy, reg_excited_states
from scope.read_write                import read_lines_file
from scope                            import __version__

class SubmissionError(RuntimeError):
    """The scheduler refused a job (sbatch/qsub exited non-zero). `reason` is the scheduler's own message."""
    def __init__(self, message: str, reason: str=""):
        super().__init__(message)
        self.reason = reason or message

##########################
###### BRANCH CLASS ######
##########################
class Branch(object):
    """
    Represents a branch of workflows attached to a system.

    Attributes:
        object_type (str):              Object category (`"branch"`).
        name (str):                     Branch name.
        path (str):                     Branch working directory.
        _system (object):               Parent system.
        workflows (list):               Workflows contained in the branch.
        results (dict):                 Branch-level results.

    Methods:
        add_workflow():                 Creates a workflow for a source.
        find_workflow():                Finds an existing workflow.
        register():                     Registers contained workflows.
        set_status():                   Updates branch status markers.
    """
    def __init__(self, path: str, name: str, _system: object, debug: int=0) -> None:
        self.version          = __version__
        self.object_type      = "branch"
        self.path             = path
        self.name             = name
        self._system          = _system

        self.creation_time    = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        self.creation_user    = set_user()

        self.workflows        = []
        self.isregistered     = False
        self.isgood           = False
        self.isfinished       = False
        self.results          = dict()
        self.status           = "active"

        ## Corrects self.path in case the user forgets to add '/' 
        if self.path[-1] != '/': self.path += '/'

    @property
    def nworkflows(self):
        return len(self.workflows)

    @property
    def njobs(self):
        return np.sum([wf.njobs for wf in self.workflows])

    @property
    def ncomputations(self):
        return np.sum([wf.ncomputations for wf in self.workflows])

    @property
    def elapsed_time(self):
        return np.sum([wf.elapsed_time for wf in self.workflows])

    ###############
    ### Results ### 
    ###############
    def add_result(self, result: object, overwrite: bool=False):
        result._object = self
        if overwrite or result.key not in self.results.keys():  self.results[result.key] = result

    def remove_result(self, key: str):
        return self.results.pop(key, None)

    #################
    ### Workflows ###
    #################
    def reset_workflows(self):
        delattr(self,"workflows"); setattr(self,"workflows", [])
        return self.workflows

    def add_workflow(self, name: str):
        ## Workflow names are de-capitalized and spaces replaced by underscores
        name = name.lower()
        name = name.replace(" ","_")
        exists, new_workflow = self.find_workflow(name)
        if not exists: 
            exists, source = self._system.find_source(name)
            if exists: 
                new_workflow = Workflow(name, source, _branch=self)
                self.workflows.append(new_workflow)
                return new_workflow
            else:
                print(f"BRANCH.ADD_WORKFLOW: Source with name {name} does not exist. Workflow could not be created")
        else:
            print(f"BRANCH.ADD_WORKFLOW: Workflow with the same name ({name}) already exists. Returning it")
    
    def find_workflow(self, name: str, debug: int=0):
        ## Workflow names are de-capitalized and spaces replaced by underscores
        name = name.lower()
        name = name.replace(" ","_")
        if debug > 1: print(f"BRANCH.FIND_WORKFLOW: Searching Workflow with {name=}:") 
        for wrk in self.workflows:
            if debug > 1: print(f"BRANCH.FIND_WORKFLOW: Comparing with",wrk.name)
            if wrk.name == name: return True, wrk 
        return False, None

    def remove_workflow(self, name: str, debug: int=0):
        found = False
        for idx, wf in enumerate(self.workflows):
            if wf.name == name and not found: found = True; found_idx = idx
        if found: del self.workflows[found_idx]

    ##############
    ### Status ###
    ##############
    def set_status(self, status: str):
        status = status.lower()
        if not hasattr(self._system,"system_path"):
            raise ValueError("BRANCH.SET_STATUS: system doesnt have system_path")
        if status not in ['active','terminated','finished']:
            raise ValueError("BRANCH.SET_STATUS: status should be 'active','terminated' or 'finished'")
        self.status = status

        ## Creates file when necessary to avoid having to load the system
        if status in ['terminated','finished']:
            if   status == 'finished':   filename = f"{self.name}_FINISHED"
            elif status == 'terminated': filename = f"{self.name}_TERMINATED"
            filepath = f"{self._system.system_path}{filename}"
            if not os.path.exists(filepath): open(filepath, "a").close() # Should create an empty file
        return self.status
    
    def read_status(self):
        """Reads branch status markers, with termination taking precedence.

        Updates and returns self.status; absent markers mean 'active'.
        """
        # scope.run_task.get_status() reads markers before the System is loaded.
        system_path = self._system.system_path
        if   os.path.isfile(f"{system_path}{self.name}_TERMINATED"):     self.status = "terminated"
        elif os.path.isfile(f"{system_path}{self.name}_FINISHED"):       self.status = "finished"
        else:                                                         self.status = "active"
        return self.status

    def clear_status(self):
        system_path = self._system.system_path
        terminated_file = f"{system_path}{self.name}_TERMINATED"
        finished_file   = f"{system_path}{self.name}_FINISHED"
        if os.path.isfile(terminated_file): os.remove(terminated_file)
        if os.path.isfile(finished_file):   os.remove(finished_file)
    
    ####################
    ### Registration ###
    ####################
    def register(self, debug: int=0):
        """Refreshes pending Job and Workflow statuses and aggregates Branch completion and success."""
        previous_status = (self.isregistered, self.isgood, self.isfinished)
        if debug > 1: print("BRANCH.REGISTER: Registering Branch:", self.name)
        allgood     = True
        allfinished = True
        if len(self.workflows) > 0:
            for wrk in self.workflows:
                # A saved Workflow can have a cached status while a child Job still needs evaluation.
                if not wrk.isregistered or any(not job.isregistered for job in wrk.jobs):
                    wrk.register(debug=debug)
                if not wrk.isgood:                       allgood     = False
                if not wrk.isfinished:                   allfinished = False
        else: 
            allgood  = False
            allfinished = False
        self.isgood     = allgood
        self.isfinished = allfinished
        self.isregistered = True
        if previous_status != (self.isregistered, self.isgood, self.isfinished): self._system.should_save = True
        if debug > 1: print("Registered Branch:", self.name, "[REG, GOOD, FIN]", self.isregistered, self.isgood, self.isfinished)

    ######
    def remove_output_lines(self):
        for wrk in self.workflows:
            for job in wrk.jobs:
                for comp in job.computations:
                    comp.delete_lines()

    #############
    ### Other ###
    #############
    def __repr__(self):
        to_print  = f'---------------------------------------------------\n'
        to_print +=  '   >>> BRANCH                                      \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' System                = {self._system.name}\n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' self.status           = {self.status}\n'
        to_print += f' self.creation_time    = {self.creation_time}\n'
        to_print += f' self.creation_user    = {self.creation_user}\n'
        to_print += f' self.path             = {self.path}\n'
        to_print += f' self.name             = {self.name}\n'
        to_print += f' Num Workflows         = {len(self.workflows)}\n'
        to_print += '\n'
        return to_print

############################
###### WORKFLOW CLASS ######
############################
class Workflow(object):
    """
    Represents the sequence of jobs applied to a single source.

    Attributes:
        object_type (str):              Object category (`"workflow"`).
        name (str):                     Workflow name.
        source (object):                Source object being processed.
        _branch (object):               Parent branch.
        jobs (list):                    Jobs in the workflow.
        results (dict):                 Workflow-level results.

    Methods:
        add_job():                      Creates a new job from input data.
        find_job():                     Locates a job by name or hierarchy.
        register():                     Registers contained jobs.
    """
    def __init__(self, name: str, source: object, _branch: object, debug: int=0) -> None:
        self.version          = __version__
        self.object_type      = "workflow"
        self._branch          = _branch
        self.path             = _branch.path
        self.name             = name
        self.source           = source
        self.jobs             = []
        self.isregistered     = False
        self.isgood           = False
        self.isfinished       = False
        self.results          = dict()

    @property
    def elapsed_time(self):
        return np.sum([jb.elapsed_time for jb in self.jobs])

    @property
    def njobs(self):
        return len(self.jobs)

    @property
    def ncomputations(self):
        return np.sum([jb.ncomputations for jb in self.jobs])

    ###############
    ### Results ###
    ###############
    def add_result(self, result: object, overwrite: bool=False):
        result._object = self
        if overwrite or result.key not in self.results.keys():  self.results[result.key] = result

    def remove_result(self, key: str):
        return self.results.pop(key, None)

    ############
    ### JOBS ### 
    ############
    def add_job(self, job_data, debug: int=0): ## As opposed to add_branch or add_workflow, add_job does not need a name, but a job_data input
        exists, new_job = self.find_job(job_data=job_data, debug=debug)
        if not exists:
            new_job = Job(job_data, _workflow=self)
            self.jobs.append(new_job)
            self.isregistered = False
        return new_job 

    def remove_job(self, name=None, hierarchy=None):
        found = False
        if name is None and hierarchy is None: print("WORKFLOW.REMOVE_JOB: Error removing job, please indicate either name, or hierarchy number")
        elif name is not None and hierarchy is not None: print("WORKFLOW.REMOVE_JOB: Error removing job, please indicate only name or hierarchy number, not BOTH")
        else:
            for idx, jb in enumerate(self.jobs):
                if name is not None and hierarchy is None:
                    name = str(name)
                    if jb.name == name and not found: found = True; found_idx = idx
                elif hierarchy is not None and name is None:
                    hierarchy = int(hierarchy)
                    if jb.hierarchy == hierarchy and not found: found = True; found_idx = idx
        if found: del self.jobs[found_idx]

    def find_job(self, name=None, hierarchy=None, job_data=None, debug: int=0):
        if name is None and hierarchy is None and job_data is not None:
            assert hasattr(job_data,"job") and hasattr(job_data,"hierarchy")
            if debug > 1: print(f"WORKFLOW.FIND_JOB: Searching Job with name: '{job_data.job}' and hierarchy '{job_data.hierarchy}'")
            for jb in self.jobs:
                if jb.name == job_data.job and jb.hierarchy == job_data.hierarchy:
                    if debug > 1: print(f"WORKFLOW.FIND_JOB: Job found")
                    return True, jb
        elif name is None and hierarchy is not None and job_data is None:  
            assert type(hierarchy) == int
            if debug > 1: print(f"WORKFLOW.FIND_JOB: Searching Job with and hierarchy '{hierarchy}'")
            for jb in self.jobs:
                if jb.hierarchy == hierarchy:
                    if debug > 1: print(f"WORKFLOW.FIND_JOB: Job found")
                    return True, jb
        elif name is not None and hierarchy is None and job_data is None:  
            assert type(name) == str
            if debug > 1: print(f"WORKFLOW.FIND_JOB: Searching Job with and name '{name}'")
            for jb in self.jobs:
                if jb.name == name:
                    if debug > 1: print(f"WORKFLOW.FIND_JOB: Job found")
                    return True, jb
        elif name is not None and hierarchy is not None and job_data is None:  
            assert type(name) == str and type(hierarchy) == int
            if debug > 1: print(f"WORKFLOW.FIND_JOB: Searching Job with name: '{name}' and hierarchy '{hierarchy}'")
            for jb in self.jobs:
                if jb.name == name and jb.hierarchy == hierarchy:
                    if debug > 1: print(f"WORKFLOW.FIND_JOB: Job found")
                    return True, jb
        return False, None

    ####################
    ### Registration ###
    ####################
    def register(self, debug: int=0):
        """Registers pending Jobs and aggregates their completion and success status."""
        previous_status = (self.isregistered, self.isgood, self.isfinished)
        if debug > 0: print("WORKFLOW.REGISTER: Registering Workflow:", self.name)
        allgood     = True
        allfinished = True
        if len(self.jobs) > 0:
            for job in self.jobs:
                if not job.isregistered:                 job.register(debug=debug)
                if not job.isgood:                       allgood     = False
                if not job.isfinished:                   allfinished = False
        else: 
            allgood     = False
            allfinished = False
        self.isgood     = allgood
        self.isfinished = allfinished
        self.isregistered = True
        if debug > 0: print("WORKFLOW.REGISTER: Registered Workflow:", self.name, "[REG, GOOD, FIN]", self.isregistered, self.isgood, self.isfinished)
        if previous_status != (self.isregistered, self.isgood, self.isfinished):
            self._branch.isregistered = False
            self._branch._system.should_save = True

    def remove_output_lines(self):
        for job in self.jobs:
            for comp in job.computations:
                comp.delete_lines()

    #############
    ### Other ###
    #############
    def __repr__(self):
        to_print  = f'---------------------------------------------------\n'
        to_print +=  '   >>> >>> WORKFLOW                                \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Source Name                 = {self.source.name}\n'
        to_print += f' Source Type                 = {self.source.object_type}\n'
        to_print += f' Source sub-Type             = {self.source.object_subtype}\n'

        if hasattr(self.source,"charge"):    
            if self.source.charge is not None: to_print += f' Source Charge               = {self.source.charge}\n'
        if hasattr(self.source,"spin"):        
            if self.source.spin is not None:   to_print += f' Source Spin                 = {self.source.spin}\n'
        if hasattr(self.source,"phase"):       
            if self.source.phase is not None:  to_print += f' Source Phase                = {self.source.phase}\n'

        to_print += f'---------------------------------------------------\n'
        to_print += f' Workflow Name               = {self.name}\n'
        to_print += f' Num Jobs                    = {len(self.jobs)}\n'
        if len(self.jobs) > 0: 
            self.jobs.sort(key=lambda x: x.hierarchy)
            to_print += f'\tLast Job Name        = {self.jobs[-1].name}\n'
            to_print += f'\tLast Job Hierarchy   = {self.jobs[-1].hierarchy}\n'
        to_print += '\n'
        return to_print

#######################
###### JOB CLASS ######
#######################
class Job(object):
    """
    Represents a logical job inside a workflow.

    Attributes:
        object_type (str):              Object category (`"job"`).
        name (str):                     Job name.
        type (str):                     Job type.
        hierarchy (int):                Execution order within the workflow.
        computations (list):            Computations created for the job.
        isregistered (bool):            Whether the Job's aggregate status has been evaluated.
        requisites (list):              Jobs that must finish first.
        constrains (list):              Jobs that block this job.

    Methods:
        add_computation():              Creates a computation for the job.
        get_wf_path():                  Returns the shared wf path for a keyword chain.
        set_computations_from_setup():  Expands the job into computations.
        set_continuation_computation(): Creates a retry or continuation run.
        check_requisites():             Evaluates job dependencies.
        register():                     Registers all computations.
    """
    def __init__(self, job_data: object, _workflow: object):        
        self.version          = __version__
        self.object_type      = "job"
        self._workflow        = _workflow
        self.source           = _workflow.source
        self.path             = _workflow.path
        self.job_data         = job_data    
        self.computations     = []
        self.isregistered     = False
        self.isgood           = False
        self.isfinished       = False
        
        ## I hate to do this; repeat variables from job_data
        self.name             = job_data.job
        self.type             = job_data.job_type
        self.istate           = job_data.istate
        self.fstate           = job_data.fstate
        self.hierarchy        = int(job_data.hierarchy)
        self.requisites       = job_data.requisites
        self.constrains       = job_data.constrains
        self.job_setup        = job_data.job_setup.lower()
        self.must_be_good     = job_data.must_be_good                

        ## Corrects self.path in case the user forgets to add '/' 
        if self.path[-1] != '/': self.path += '/'
        ## Corrects self.job_setup in case the user forgets to change
        if self.type == 'findiff': self.job_setup = 'findiff'
        
    @property
    def elapsed_time(self):
        return np.sum([comp.elapsed_time if hasattr(comp, "elapsed_time") else 0.0 for comp in self.computations])

    @property
    def ncomputations(self):
        return len(self.computations)

    def get_wf_path(self, keyword: str='', debug: int=0) -> str | None:
        """Returns the planned Job/Workflow wf path for a keyword chain, or None when disabled.

        save_wf='job' (also legacy True) uses the Job's name and directory. 'workflow'
        uses the Workflow's name and directory, with a workflow_ marker in the filename.
        The system, source and optional keyword keep chains separate. Steps and runs
        share each path. QE uses a .save directory; Gaussian uses a .chk file.
        Software is taken from the Job's computations, which must use one backend.
        The path does not imply usable data. Missing save_wf in older Jobs means disabled.
        """
        save_wf = getattr(self.job_data, 'save_wf', False)
        if not save_wf: return None
        if not self.computations: raise ValueError("JOB.GET_WF_PATH: No computations are available to determine the software")
        software = self.computations[0].software
        if any(comp.software != software for comp in self.computations): raise ValueError("JOB.GET_WF_PATH: Job computations must use the same software")
        if   software == 'qe':  extension = '.save'
        elif software == 'g16': extension = '.chk'
        else: raise ValueError(f"JOB.GET_WF_PATH: software '{software}' is not supported")

        filename = Filename()
        filename.add_item(Filename_item('sys_name', self.source._sys.name))
        filename.add_item(Filename_item('sou_name', self.source.name))
        if save_wf == 'workflow':
            filename.add_item(Filename_item('workflow_name', self._workflow.name, prefix='workflow_'))
            path = self._workflow.path
        else:
            filename.add_item(Filename_item('job_name', self.name))
            path = self.path
        if keyword != '': filename.add_item(Filename_item('keyword', keyword))
        wf_path = os.path.join(path, filename.get_name(suffix=extension))
        if debug > 0: print(f"JOB.GET_WF_PATH: {keyword=}, {wf_path=}")
        return wf_path

    def check_job_data(self, inp_path: str, debug: int=0):
        from scope.classes_input import set_input_data
        if debug > 0: print(f"CHECK_JOB_DATA: reading job_data from path: {inp_path}")
        _, _, new_job_data, _ = set_input_data(inp_path, debug=0)
        old_job_data    = self.job_data 
        if new_job_data != old_job_data: 
            print(f"CHECK_JOB_DATA: identified changes in job_data for job.name={self.name}")
            self.update_job_data(old_job_data, new_job_data) 
            for comp in self.computations:
                comp.check_qc_data(inp_path=inp_path, debug=debug)
            return True
        if debug > 0: print(f"CHECK_JOB_DATA: no changes in job_data")
        return False

    def update_job_data(self, old_job_data, new_job_data, debug: int=0):
        """Applies incoming Job settings and retains old settings absent from them.

        Incoming settings include input defaults. Updates the Job attributes
        that mirror job_data and marks changed settings for saving.
        """
        self.job_data         = new_job_data
        self.job_data        += old_job_data
        ## This is done to mimic the __init of a job class
        self.name             = new_job_data.job.lower()
        self.type             = new_job_data.job_type.lower()
        self.istate           = new_job_data.istate
        self.fstate           = new_job_data.fstate
        self.hierarchy        = int(new_job_data.hierarchy)
        self.requisites       = new_job_data.requisites
        self.constrains       = new_job_data.constrains
        self.job_setup        = new_job_data.job_setup.lower()
        self.must_be_good     = new_job_data.must_be_good                
        if self.job_data != old_job_data: self._workflow._branch._system.should_save = True
        self.check_requisites()

    def get_max_step(self, debug: int=0):
        max_step = 0
        for idx, comp in enumerate(self.computations):
            if comp.step > max_step: 
                max_step = comp.step
        return max_step

    def check_convergence(self, comp: object=None, debug: int=0):
        """Returns whether a job with 'rep_opt' setup meets its stopping criteria.

        With comp, evaluates that Computation against the latest attempt of the
        preceding step with the same keyword. This supports checking individual
        steps while run_task() walks through a Job's history. With comp=None,
        requires convergence of the latest step and run of every keyword chain.

        Requires a successful, finished registration and an energy change within
        energy_thres (Hartree). QE also requires the maximum absolute force
        component below qc_data.forc_conv (Ry/Bohr). Missing results fail the
        check. Returns a boolean without changing Job status; register() stores
        the overall result in isconverged.
        """
        from scope.other import check_convergence
        if comp is None:
            latest = {}
            for item in self.computations:
                previous = latest.get(item.keyword)
                if previous is None or (item.step,item.run_number) > (previous.step,previous.run_number): latest[item.keyword] = item
            return bool(latest) and all(self.check_convergence(comp=item, debug=debug) for item in latest.values())

        previous = [item for item in self.computations if item.keyword == comp.keyword and item.step == comp.step-1 and not item.has_update]
        previous = max(previous, key=lambda item: item.run_number) if previous else None
        energy = getattr(comp, 'energy', None)
        previous_energy = getattr(previous, 'energy', None)
        energy_change = None
        energy_converged = False
        if previous is not None and previous.isregistered and getattr(previous,'isfinished',False) and energy is not None and previous_energy is not None and np.isfinite(energy) and np.isfinite(previous_energy):
            energy_change = abs(energy-previous_energy)
            energy_converged = check_convergence([previous_energy,energy], 1, self.job_data.energy_thres)

        if debug > 0:
            change = f'{energy_change:.3e}' if energy_change is not None else 'unavailable'
            print(f"REP_OPT: step {comp.step}, keyword={comp.keyword!r}")
            print(f"    Energy change: {change} Ha; threshold {self.job_data.energy_thres:.3e} — {'passed' if energy_converged else 'failed'}")

        forces_converged = True
        if comp.software == 'qe':
            forces = getattr(comp, 'forces', None)
            valid_forces = forces is not None and np.shape(forces) == (len(comp.source.labels),3) and np.all(np.isfinite(forces))
            forces_converged = valid_forces and np.max(np.abs(forces)) < comp.qc_data.forc_conv
            if debug > 0:
                force = f'{np.max(np.abs(forces)):.3e}' if valid_forces else 'unavailable'
                print(f"    Maximum force: {force} Ry/Bohr; threshold {comp.qc_data.forc_conv:.3e} — {'passed' if forces_converged else 'failed'}")
        if debug > 0: print(f"    Optimizer accepted: {getattr(comp,'isgood',False)}; computation status: {getattr(comp,'status','unknown')}")
        return bool(comp.isregistered and getattr(comp,'isfinished',False) and getattr(comp,'isgood',False) and energy_converged and forces_converged)

    def find_computation(self, keyword: str='', step: int=1, run_number: int=1, debug: int=0):
        for comp in self.computations:
            if not hasattr(comp,"step"): comp.step = 1
            if comp.keyword == keyword and comp.step == step and comp.run_number == run_number: this_comp = comp; return True, this_comp
        return False, None

    def add_computation(self, qc_data: object, step: int=1, path: str='', comp_keyword: str='', is_update: bool=False, debug: int=0):
        ## Name of the computation and file paths are not created automatically. Use self.set_name and self.set_paths
        if path == '': path = self.path
        new_computation = Computation(self, qc_data, step, path, comp_keyword, is_update=is_update, debug=debug)
        self.computations.append(new_computation)
        return new_computation 
    
    def remove_computation(self, comp_keyword=None, comp_step=None, comp_index=None, remove_files: bool=False, debug: int=0):
        found = False
        for idx, comp in enumerate(self.computations):
            if comp_index is None and comp_step is None and comp_keyword is not None: 
                if comp.keyword == str(comp_keyword): found = True; found_idx = idx
            elif comp_index is not None and comp_step is None and comp_keyword is None: 
                if comp.index == int(comp_index): found = True; found_idx = idx
            elif comp_index is None and comp_step is not None and comp_keyword is None: 
                if comp.step == int(comp_step): found = True; found_idx = idx
        if found: 
            to_delete = self.computations[found_idx]
            if remove_files: 
                to_delete.check_files() 
                if to_delete.input_exists:   os.remove(to_delete.inp_path) 
                if to_delete.output_exists:  os.remove(to_delete.out_path) 
                if to_delete.subfile_exists: os.remove(to_delete.sub_path) 
            del self.computations[found_idx]
            
    def check_requisites(self, debug: int=0) -> bool:
        """Refreshes related Jobs and evaluates their dependencies and constraints."""
        # Previously completed finite-difference Jobs may still lack the reference SCF.
        if self.job_setup == 'findiff' and not any(comp.keyword == 'ref' for comp in self.computations): self.register(debug=max(debug-1,0))
        self.requisites_fulfilled = False
        self.constrains_fulfilled = False
        requisites_fulfilled = np.zeros((len(self.requisites)))  ## To be correct, all must be 1
        constrains_fulfilled = np.zeros((len(self.constrains)))  ## To be correct, all must be 0
        if debug > 1: print("JOB.CHECK_REQUISITES: Requisites", self.requisites, "for job:",self.name)
        if debug > 1: print("JOB.CHECK_REQUISITES: Constrains", self.constrains, "for job:",self.name)
        for idx, job in enumerate(self._workflow.jobs):

            if self != job:
                ## If necessary, it registers any related job
                if debug > 1: print("JOB.CHECK_REQUISITES: Evaluating Job with name:", job.name)
                if debug > 1: print("JOB.CHECK_REQUISITES: Evaluating Job, isregistered:", job.isregistered)
                if debug > 1: print("JOB.CHECK_REQUISITES: Evaluating Job, isgood:", job.isgood)
                if debug > 1: print("JOB.CHECK_REQUISITES: Evaluating Job, isfinished:", job.isfinished)
                if job.name in self.requisites or job.name in self.constrains:
                    if debug > 1: print("JOB.CHECK_REQUISITES: Refreshing Previous Job", job.name)
                    job.register(debug=debug)
                    if debug > 1: print("JOB.CHECK_REQUISITES: Registered Job while checking requisites", job.name)
                    if debug > 1: print(job.name, job.isregistered, job.isgood, job.isfinished)

                ## Evaluates Requisites and Constrains
                if job.name in self.requisites and job.isfinished:
                    if job.must_be_good and job.isgood: 
                        requisites_fulfilled[where_in_array(self.requisites,job.name)[0]] = 1
                        if debug > 1: print("JOB.CHECK_REQUISITES: Requisite: ", job.name, "fulfilled case 1")
                    if not job.must_be_good:
                        requisites_fulfilled[where_in_array(self.requisites,job.name)[0]] = 1
                        if debug > 1: print("JOB.CHECK_REQUISITES: Requisite: ", job.name, "fulfilled case 2")
                elif job.name in self.constrains and job.isfinished and job.isgood: 
                    constrains_fulfilled[where_in_array(self.constrains,job.name)[0]] = 1
                    if debug > 1: print("JOB.CHECK_REQUISITES: Constrain: ", job.name, "not fulfilled")
                elif job.name == self.name and 'self' in self.constrains and job.isfinished and job.isgood: 
                    if self.job_setup != 'find_minimum':
                        constrains_fulfilled[where_in_array(self.constrains,'self')[0]] = 1
                        if debug > 1: print("JOB.CHECK_REQUISITES: Constrain: ", job.name, "in self not fulfilled")
                elif job.name not in self.requisites and job.name not in self.constrains:
                    if debug > 1: print("JOB.CHECK_REQUISITES: Unrelated or Unregisterd Job with name:", job.name)
                elif job.name in self.requisites and not job.isfinished:
                    if debug > 1: print("JOB.CHECK_REQUISITES: Job in Requisites has not finished:", job.name)

        # Takes Decision
        if all(a == 1 for a in requisites_fulfilled) or len(self.requisites) == 0: self.requisites_fulfilled = True
        if all(b == 0 for b in constrains_fulfilled) or len(self.constrains) == 0: self.constrains_fulfilled = True
        if self.requisites_fulfilled and self.constrains_fulfilled: 
            if debug > 1: print("JOB.CHECK_REQUISITES: Requisites fulfilled")
            return True
        else: 
            if not   self.requisites_fulfilled: 
                if debug > 1: print("JOB.CHECK_REQUISITES: Requisites NOT fulfilled")
            elif not self.constrains_fulfilled: 
                if debug > 1: print("JOB.CHECK_REQUISITES: Constrains NOT fulfilled")
            return False

    def remove_output_lines(self):
        for comp in self.computations:
            comp.delete_lines()

###############################
### Create Computations Set ###
###############################
    def set_computations_from_setup(self, qc_data: object, debug: int=0):
        """Creates computations required by the Job setup without duplicating existing ones."""

        #####################
        ## 1- Setup for regular computations: "1 job => 1 computation"
        #####################
        if self.job_setup == "regular":
            exists, new_comp = self.find_computation()
            if not exists: new_comp = self.add_computation(qc_data, 1, self.path, comp_keyword="", is_update=False, debug=debug)
            new_comp.qc_data._add_attr("istate",self.istate)         
            new_comp.qc_data._add_attr("fstate",self.fstate)         
            new_comp.set_name()
            new_comp.set_paths()

        #####################
        ## 2- Starts a minimum search by displacing the initial State along its imaginary modes
        #####################
        elif self.job_setup == 'find_minimum':
            if self.computations or self._workflow._branch.read_status() == 'terminated': return ''
            if not self.check_requisites(debug=max(debug-1,0)): return ''
            found, state = self.source.find_state(self.istate)
            if not found: return ''

            # Uses the last successful frequency calculation on the initial State, if available.
            frequency_comp = None
            for comp in reversed(state.computations):
                if comp.type == 'freq' and comp.isregistered and getattr(comp,'isgood',False) and getattr(comp,'isfinished',False) and not comp.check_updates():
                    frequency_comp = comp
                    break
            return self._add_minimum_search_step(state, qc_data, 1, frequency_comp, debug=debug)
        
        #####################
        ## 3- Setup for finite Differences
        #####################
        elif self.job_setup == "findiff":
            from scope.findiff import findiff_displacements
            # Limits the finite difference to periodic QE SCF jobs with a cell source.
            if qc_data.software != 'qe' or qc_data.comp_type != 'scf' or self.source.object_type != 'cell': 
                raise ValueError("FINDIFF: Use a periodic source with software=qe and comp_type=scf")

            # Finds the fixed geometry and cell used for the reference and all displacements.
            found, initial_state = find_state(self.source, self.istate)
            if not found or not hasattr(initial_state,'coord') or not hasattr(initial_state,'cell_vector'): 
                raise ValueError("FINDIFF: Reference State requires coordinates and cell vectors")

            # Defines and takes default parameters for the job, in case they are not specified in the input. 
            step  = getattr(self.job_data,'findiff_displacement',0.01)
            units = getattr(self.job_data,'findiff_units','bohr')

            # Creates the displacements and assigns them a name.
            geoms, names = findiff_displacements(initial_state.coord, step, units)
            geoms.append(np.array(initial_state.coord,dtype=float,copy=True))
            names.append('ref')
            prefix = f"findiff_{self._workflow._branch.name}_{self._workflow.name}_{self.name}"
            state_names = [prefix+'_ref' if name == 'ref' else prefix+name for name in names]
            if self.istate == self.fstate and self.istate in state_names:
                raise ValueError(f"FINDIFF: Shared State {self.istate!r} is reserved for an SCF of this Job")
            os.makedirs(self.path, exist_ok=True)
            for geo, keyword, state_name in zip(geoms, names, state_names):
                exists, displ_state = find_state(self.source, state_name)
                if exists:
                    condition1 = list(displ_state.labels) == list(initial_state.labels)                              # Checks that the labels are the same
                    condition2 = np.allclose(displ_state.coord, geo, rtol=0, atol=1e-12)                             # Checks that the coordinates are the same
                    condition3 = np.allclose(displ_state.cell_vector, initial_state.cell_vector, rtol=0, atol=1e-12) # Checks that the cell vectors are the same
                    matches = condition1 and condition2 and condition3
                    if not matches: raise ValueError("FINDIFF: Reference geometry or step changed; use a new Job for a new batch of displacements")
                else:
                    displ_state = self.source.add_state(state_name)
                    displ_state.set_geometry(list(initial_state.labels), geo)
                    displ_state.set_cell(deepcopy(initial_state.cell_vector), deepcopy(initial_state.cell_param))
                    self._workflow._branch._system.should_save = True

                # Each SCF reads and writes its own State, including the undisplaced reference SCF.
                exists, new_comp = self.find_computation(keyword=keyword)
                if not exists:
                    displaced_qc = deepcopy(qc_data)
                    displaced_qc._mod_attr('istate', state_name)
                    displaced_qc._mod_attr('fstate', state_name)
                    displaced_qc._mod_attr('print_forces', True)
                    new_comp = self.add_computation(displaced_qc, 1, self.path, comp_keyword=keyword, is_update=False, debug=max(debug-1,0))
                    new_comp.set_name()
                    new_comp.set_paths()
                    self._workflow._branch._system.should_save = True
            if debug > 0: print(f"FINDIFF: {len(names)-1} displacements and reference SCF; one-sided step {step:g} {units}")

        #####################
        ## 4- Setup for repetitive optimizations (rep_opt): consecutive opt jobs until energy is stable
        ##    Here, it only needs to create the first computation. 
        ##    Following ones are created in "self.set_continuation_computation()"
        #####################
        elif self.job_setup == "rep_opt":
            print(f"SET COMPUTATIONS FROM SETUP: repetitive optimization (rep_opt) selected")
            exists, new_comp = self.find_computation()    # Searches for first step and first run_number computation
            if not exists: new_comp = self.add_computation(qc_data, 1, self.path, comp_keyword="", is_update=False, debug=debug)
            new_comp.qc_data._add_attr("istate",self.istate)         
            new_comp.qc_data._add_attr("fstate",self.fstate)         
            new_comp.set_name()
            new_comp.set_paths()
            if not hasattr(self,"energies"): self.energies = np.zeros((self.job_data.max_steps))

        else: raise ValueError(f"SET COMPUTATIONS FROM SETUP: Unknown job_setup {self.job_setup!r}")

###############################
## Continuation Computations ##
###############################
    def continue_minimum_search(self, comp: object, debug: int=0) -> str:
        """Evaluates the matching frequency result after a completed minimum-search optimization.

        Only the latest optimization run of the latest step can advance the search.
        A finished frequency Job on the same State and step supplies the modes.
        Returns the cycle-limit report or an empty string.
        """
        if self.job_setup != 'find_minimum' or not self.computations or not comp.isregistered: return ''
        if comp is not max(self.computations, key=lambda item: (item.step, item.run_number)): return ''
        if self._workflow._branch.read_status() == 'terminated': return ''
        if any(item.keyword != '' for item in self.computations): raise ValueError("SET_FIND_MINIMUM: Computation keywords must be empty")
        self.register(debug=max(debug-1,0))
        if not self.isgood or not self.isfinished or comp.has_update: return ''

        # Finds the frequency Job that uses this optimization's final State.
        candidates = [job for job in self._workflow.jobs if job.type == 'freq' and self.name in job.requisites and job.istate == self.fstate == job.fstate]
        if not candidates: return ''
        if len(candidates) != 1: raise ValueError("SET_FIND_MINIMUM: Requires a single dependent frequency Job using the optimization's final State")
        frequency_job = candidates[0]
        if not frequency_job.computations: return ''
        if any(item.keyword != '' for item in frequency_job.computations): raise ValueError("SET_FIND_MINIMUM: Frequency computation keywords must be empty")
        frequency_comp = max(frequency_job.computations, key=lambda item: (item.step, item.run_number))
        if frequency_comp.step != comp.step: return ''
        frequency_job.register(debug=max(debug-1,0))
        if not frequency_job.isgood or not frequency_job.isfinished or frequency_comp.has_update: return ''

        # Takes optimization settings from the earliest available run of this step.
        first_run = min((item for item in self.computations if item.step == comp.step), key=lambda item: item.run_number)
        found, state = self.source.find_state(self.fstate)
        if not found: return ''
        return self._add_minimum_search_step(state, first_run.qc_data, comp.step+1, frequency_comp, debug=debug)

    def _add_minimum_search_step(self, state: object, qc_data: object, step: int, frequency_comp: object=None, debug: int=0) -> str:
        """Adds a correction step by displacing the State along its imaginary modes.

        Reads mode vectors from the supplied frequency output when available.
        Each Gaussian optimization uses the settings for its correction cycle.
        Later steps also create the matching frequency computation. Returns a
        report when imaginary modes remain at the cycle limit, or an empty string.
        """
        from scope.vnm_tools import displace_neg_freqs

        branch = self._workflow._branch
        if not hasattr(state,'coord') or not getattr(state,'VNMs',None):
            if debug > 0: print(f"SET_FIND_MINIMUM: {self.name} --> waiting for geometry and frequencies")
            return ''
        labels = state.labels
        coord  = state.coord
        vnms   = state.VNMs

        # Reads eigenvectors from the selected frequency output, retaining the State geometry
        if frequency_comp is not None:
            frequency_comp.check_files()
            if not frequency_comp.input_exists or not frequency_comp.output_exists: return ''
            frequency_comp.read_lines()
            try:
                frequency_comp.create_output(debug=max(debug-1,0))
                vnms = frequency_comp.output.get_vnms(witheigen=True, debug=max(debug-1,0))
            finally:
                frequency_comp.delete_output()
                frequency_comp.delete_lines()
        if not vnms or any(not np.isfinite(vnm.freq_cm) for vnm in vnms): raise ValueError("SET_FIND_MINIMUM: Valid frequencies are required")
        negative = [vnm for vnm in vnms if vnm.freq_cm < 0]
        if not negative:
            if debug > 0: print(f"SET_FIND_MINIMUM: {self.source.name}/{self.name} --> no negative frequencies")
            return ''
        max_steps = getattr(self.job_data,'max_steps',5)
        if step > max_steps:
            return f"Minimum search exhausted {max_steps} cycles with {len(negative)} negative frequencies: {frequency_comp.out_path if frequency_comp is not None else self.name} --> Review the geometry and optimization settings.\n"
        if labels is None or coord is None or np.shape(coord) != (len(labels),3): raise ValueError("SET_FIND_MINIMUM: State geometry is unavailable")
        for vnm in negative:
            if not getattr(vnm,'has_mode',False) or list(vnm.labels) != list(labels): raise ValueError("SET_FIND_MINIMUM: Imaginary-mode vectors must match the State atom order")
            if list(vnm.atomidxs) not in [list(range(len(labels))),list(range(1,len(labels)+1))]: raise ValueError("SET_FIND_MINIMUM: Mode atoms must follow the geometry's atom order")
        displaced_coord = displace_neg_freqs(coord, vnms, debug=max(debug-1,0))

        # Creates the displaced State and its optimization.
        displaced_name = f'displaced_{branch.name}_{self.name}_s{step}'
        found, displaced = self.source.find_state(displaced_name)
        if found: raise ValueError(f"SET_FIND_MINIMUM: State {displaced_name!r} exists without its computation")
        displaced = self.source.add_state(displaced_name)
        displaced.set_geometry(labels, displaced_coord, debug=max(debug-1,0))
        if hasattr(state,'cell_vector'): displaced.set_cell(state.cell_vector)
        new_qc = deepcopy(qc_data)
        new_qc._mod_attr('istate',displaced_name)
        new_qc._mod_attr('fstate',self.fstate)
        if new_qc.software == 'g16' and new_qc.comp_type == 'opt':
            from scope.software.gaussian.g16_recovery import get_g16_minimum_search_settings
            for setting,value in get_g16_minimum_search_settings(step).items():
                new_qc._mod_attr(setting,value)
        new_comp = self.add_computation(new_qc, step=step, debug=max(debug-1,0))
        new_comp.origin = 'find_minimum'
        new_comp.set_name()
        new_comp.set_paths()

        # The first frequency step comes from its own task. Later cycles keep both Jobs at the same step.
        self.register(debug=max(debug-1,0))
        if step > 1:
            frequency_job = frequency_comp._job
            new_qc = deepcopy(frequency_comp.qc_data)
            new_comp = frequency_job.add_computation(new_qc, step=step, debug=max(debug-1,0))
            new_comp.origin = 'find_minimum'
            new_comp.set_name()
            new_comp.set_paths()
            frequency_job.register(debug=max(debug-1,0))
        self._workflow.register(debug=max(debug-1,0))
        branch.register(debug=max(debug-1,0))
        branch.clear_status()
        branch.set_status('active')
        branch._system.should_save = True
        if debug > 0: print(f"SET_FIND_MINIMUM: {self.source.name}/{self.name} --> prepared cycle {step}/{max_steps} for {len(negative)} negative frequencies")
        return ''

    def set_continuation_computation(self, comp: object, typ: str, debug: int=0):
        if debug > 1: print("Set_Continuation_Comp: Creating new computation to continue job. Type:", typ, "Path:", comp.path)
    
        # 0-We make sure that the new_run does not exist. If so, we return it directly:
        if typ == 'rep_opt':
            if comp.step >= getattr(self.job_data,'max_steps',5):
                if debug > 0: print("JOB.SET_CONTINUATION_COMP: Maximum repetitive optimization steps reached")
                return None
            exists, new_comp = self.find_computation(keyword=comp.keyword, step=comp.step+1, run_number=1)
        else: exists, new_comp = self.find_computation(keyword=comp.keyword, step=comp.step, run_number=comp.run_number+1)
        if exists:
            if typ != 'rep_opt': comp.has_update = True
            print("Set_Continuation_Comp: Continuation Computation exists")
            return new_comp

        ###############################
        ## Operates Depending on typ ##
        ###############################
        if typ == "opt":
            new_comp = self.add_computation(comp.qc_data, comp.step, comp.path, comp_keyword=comp.keyword, is_update=True, debug=debug)
            new_comp.qc_data = deepcopy(comp.qc_data)
            new_comp.set_name()
            new_comp.set_paths()
            update_fstate = True

        elif typ == "ts":
            ## In TS searches, if it doesn't work the first time, we go for calcAll
            new_comp = self.add_computation(comp.qc_data, comp.step, comp.path, comp_keyword=comp.keyword, is_update=True, debug=debug)
            new_comp.qc_data = deepcopy(comp.qc_data)
            new_comp.set_name()
            new_comp.set_paths()
            new_comp.qc_data._mod_attr("fctype","calcall")
            print("JOB.SET_CONTINUATION_COMP: recalcFC changed to calcAll in G16 Input")
            update_fstate = False ## In TS searches, it is preferable to retry from istate, rather than continuing from fstate

        elif typ == "scf":
            qe_settings = None
            if comp.qc_data.software == "qe":

                # SCF recovery uses at most five runs after changing the mixing mode.
                local_tf_attempts = sum(1 for old_comp in self.computations if old_comp.keyword == comp.keyword and old_comp.step == comp.step and getattr(old_comp.qc_data,"mix_mode","plain").lower() == "local-tf")
                if local_tf_attempts >= 5:
                    comp.has_update = False
                    if debug > 0: print("JOB.SET_CONTINUATION_COMP: Maximum number of automatic local-TF QE SCF attempts reached")
                    return None

                # Evaluates the scf behavior of the current job
                if not hasattr(comp,"output"): comp.create_output(debug=max(debug - 1, 0))
                behavior       = comp.output.assess_scf_convergence(debug=max(debug - 1, 0))
                # In case default values were not set up by fill_qc_data()
                old_mix_beta   = getattr(comp.qc_data,"mix_beta",0.7)
                old_mix_mode   = getattr(comp.qc_data,"mix_mode","plain")
                old_mix_ndim   = getattr(comp.qc_data,"mix_ndim",8)
                old_maxstep    = getattr(comp.qc_data,"elec_maxstep",200)
                new_mix_beta   = old_mix_beta
                new_mix_mode   = old_mix_mode
                new_mix_ndim   = old_mix_ndim
                new_maxstep    = old_maxstep

                # Use the alternative mixing mode after at most ten attempts.
                if comp.run_number >= 10 and old_mix_mode.lower() != "local-tf":
                    new_mix_beta = min(old_mix_beta,0.10)
                    new_mix_mode = "local-TF"
                    new_mix_ndim = max(old_mix_ndim,12)
                elif behavior == "oscillating":
                    new_mix_beta = max(0.05,round(min(old_mix_beta * 0.5,0.20),2))
                    new_mix_ndim = min(max(old_mix_ndim + 4,12),20)
                    new_maxstep  = min(old_maxstep,100)
                elif behavior == "slow":
                    new_maxstep = min(max(old_maxstep + 100,int(old_maxstep * 1.5)),500)
                else:
                    new_mix_beta = max(0.05,min(old_mix_beta,0.10))
                    new_mix_ndim = max(old_mix_ndim,12)

                # Do not submit the same ineffective settings again. Change mode early when possible.
                old_settings = (old_mix_beta, old_mix_mode, old_mix_ndim, old_maxstep)
                new_settings = (new_mix_beta, new_mix_mode, new_mix_ndim, new_maxstep)
                if new_settings == old_settings:
                    if old_mix_mode.lower() != "local-tf":
                        new_mix_beta = min(old_mix_beta,0.10)
                        new_mix_mode = "local-TF"
                        new_mix_ndim = max(old_mix_ndim,12)
                    else:
                        comp.has_update = False
                        if debug > 0: print("JOB.SET_CONTINUATION_COMP: QE SCF recovery settings exhausted")
                        return None
                qe_settings = (behavior, old_settings, (new_mix_beta, new_mix_mode, new_mix_ndim, new_maxstep))

            new_comp = self.add_computation(comp.qc_data, comp.step, comp.path, comp_keyword=comp.keyword, is_update=True, debug=debug)
            new_comp.qc_data = deepcopy(comp.qc_data)
            new_comp.set_name()
            new_comp.set_paths()
            update_fstate = True
            if qe_settings is not None:
                new_comp.origin = 'qe_scf_recovery_legacy'
                behavior, old_settings, new_settings = qe_settings
                new_comp.qc_data._mod_attr("mix_beta",new_settings[0])
                new_comp.qc_data._mod_attr("mix_mode",new_settings[1])
                new_comp.qc_data._mod_attr("mix_ndim",new_settings[2])
                new_comp.qc_data._mod_attr("elec_maxstep",new_settings[3])
                new_comp.qc_data._mod_attr("verbosity","high")
                if debug > 0:
                    print(f"JOB.SET_CONTINUATION_COMP: QE SCF behavior: {behavior}")
                    print(f"JOB.SET_CONTINUATION_COMP: mixing_beta: {old_settings[0]} -> {new_settings[0]}")
                    print(f"JOB.SET_CONTINUATION_COMP: mixing_mode: {old_settings[1]} -> {new_settings[1]}")
                    print(f"JOB.SET_CONTINUATION_COMP: mixing_ndim: {old_settings[2]} -> {new_settings[2]}")
                    print(f"JOB.SET_CONTINUATION_COMP: electron_maxstep: {old_settings[3]} -> {new_settings[3]}")

        elif typ == "rep_opt":
            new_comp            = self.add_computation(comp.qc_data, comp.step+1, comp.path, comp_keyword=comp.keyword, is_update=False, debug=debug)
            new_comp.qc_data    = deepcopy(comp.qc_data)
            new_comp.step       = comp.step + 1
            new_comp.set_name()
            new_comp.set_paths()
            update_fstate = True
            print(f"JOB.SET_CONTINUATION_COMP: Repetitive Optimization Created with {new_comp.name=}")

        else: raise ValueError(f"JOB.SET_CONTINUATION_COMP: received unknown type of continuation computation: {typ=}")

        print(f"JOB.SET_CONTINUATION_COMP: set new computation with {new_comp.run_number=} and {new_comp.step=}")
    
        ######
        ## Continue from a valid fstate only when requested by the continuation type.
        #####
        if  hasattr(comp.qc_data,"fstate"):
            iscorrect = comp.verify_state(comp.qc_data.fstate, target='opt')
            if iscorrect and update_fstate:
                new_comp.qc_data._add_attr("istate",comp.qc_data.fstate)
                new_comp.qc_data._add_attr("fstate",comp.qc_data.fstate)
                print("JOB.SET_CONTINUATION_COMP: istate of new computation is modified to", new_comp.qc_data.istate)
                print("JOB.SET_CONTINUATION_COMP: fstate of new computation is modified to", new_comp.qc_data.fstate)
            else: 
                print("JOB.SET_CONTINUATION_COMP: istate of new computation remains as:", new_comp.qc_data.istate)
                print("JOB.SET_CONTINUATION_COMP: fstate of new computation remains as:", new_comp.qc_data.fstate)
    
        if typ != "rep_opt": comp.has_update = True
        return new_comp

####################
### Registration ###
####################
    def register(self, debug: int=0):
        """Registers available Computation outputs and evaluates Job completion and convergence.

        Sets isregistered once the Job's status has been evaluated. An empty Job
        then has isregistered=True, isgood=False and isfinished=False. A change
        in status marks the System for saving and the parent Workflow for reevaluation.
        """
        previous_status = (self.isregistered, self.isgood, self.isfinished, getattr(self,'isconverged',None))
        if debug > 1: print("JOB.REGISTER: Registering Job:", self.name)

        ##########################################################################
        #### Irrespectively of the setup, we try to register all computations ####
        ##########################################################################
        allgood     = True
        allfinished = True
        ncurrent    = 0
        if len(self.computations) > 0:
            for idx, comp in enumerate(self.computations):
                comp.check_updates(debug=max(debug - 1, 0))
                if not comp.has_update:  # if has_update is True, it means that there is another computation of the same type with a different run_number
                    ncurrent += 1
                    if debug > 1: print("Registering Job: Evaluating computation with run_number:", comp.run_number)
                    comp.check_files()
                    if comp.output_exists:
                        if not comp.isregistered:                     worked = comp.register(debug=debug)
                        else:                                         worked = True
                        if not worked or not comp.isgood:             allgood     = False
                        if not worked or not comp.isfinished:         allfinished = False
                    else:                            
                        allgood     = False 
                        allfinished = False
        else:                            
            allgood     = False 
            allfinished = False
        if ncurrent == 0:
            allgood     = False
            allfinished = False

        # Assemble the finite-difference result only after all current attempts succeeded.
        if self.job_setup == 'findiff' and (ncurrent != 6*len(self.source.labels)+1 or not any(comp.keyword == 'ref' and not comp.has_update for comp in self.computations)):
            allgood     = False
            allfinished = False
        if allgood and self.job_setup == 'findiff':
            from scope.register_data import reg_findiff
            allgood = reg_findiff(self, debug=max(debug-1,0))

        self.isgood       = allgood
        self.isfinished   = allfinished
        self.isregistered = True
        if self.job_setup == 'rep_opt':
            self.isconverged = self.check_convergence(debug=max(debug - 1,0))
            self.isgood      = bool(allfinished and self.isconverged)
        if debug > 1: print("Registered Job:", self.name, "[REG, GOOD, FIN]", self.isregistered, self.isgood, self.isfinished)
        if previous_status != (self.isregistered, self.isgood, self.isfinished, getattr(self,'isconverged',None)):
            self._workflow.isregistered = False
            self._workflow._branch._system.should_save = True

#############
### Other ###
#############
    def __repr__(self):
        if not hasattr(self,"source"): self.source = self._workflow.source 
        to_print  = f'---------------------------------------------------\n'
        to_print +=  '   >>> >>> >>> JOB                                 \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Source Type           = {self.source.object_type}\n'
        to_print += f' Source Name           = {self.source.name}\n'
        to_print += f' Branch Name           = {self._workflow._branch.name}\n'
        to_print += f' Workflow Name         = {self._workflow.name}\n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Job path              = {self.path}\n'
        to_print += f' Job name              = {self.name}\n'
        to_print += f' Job type              = {self.type}\n'
        to_print += f' Job hierarchy         = {self.hierarchy}\n'
        to_print += f' Job requisites        = {self.requisites}\n'
        to_print += f' Job constrains        = {self.constrains}\n'
        to_print += f' Job setup             = {self.job_setup}\n'
        to_print += f' Num Computations      = {len(self.computations)}\n'
        if self.job_setup == "rep_opt": to_print += f' Num Steps             = {self.get_max_step()}\n'
        to_print += '----------------------------------------------------\n'
        to_print += f' self.isregistered (Temp) = {self.isregistered}\n'
        to_print += f' self.isgood       (Temp) = {self.isgood}\n' 
        to_print += f' self.isfinished   (Temp) = {self.isfinished}\n' 
        to_print += '\n'
        return to_print

###########################
#### COMPUTATION CLASS ####
###########################
class Computation(object):
    """
    Represents a single software execution generated from a job.

    Attributes:
        object_type (str):              Object category (`"computation"`).
        _job (object):                  Parent job.
        qc_data (object):               Quantum-chemistry input parameters.
        software (str):                 Software backend identifier.
        type (str):                     Computation type.
        step (int):                     Step number in the job setup.
        run_number (int):               Retry or update counter.
        origin (str | None):            Creation reason, such as 'g16_ts_recovery_standard'; None for ordinary Computations.
        job_id (int | str | None):     Last scheduler ID, when recorded. Array elements use 'arrayID_index' on Slurm and 'arrayID.index' on SGE.
        wf_path (str | None):           Planned wf location when job_data.save_wf is enabled, otherwise None.
        energy (float | None):          Created by energy registration, in Hartree.
        forces (list | None):           Created by optimization registration, in the parser's units.

    Methods:
        set_name():                     Builds the computation name.
        set_paths():                    Builds input, output, and submission paths.
        check_files():                  Checks expected files on disk.
        prepare_input():                Writes or reuses the computation input file.
        create_output():                Creates a parser object for the output.
        run():                          Generates inputs and optionally submits.
        register():                     Parses and registers output data.
    """
    def __init__(self, _job: object, qc_data: object, step: int, path: str, keyword: str, is_update: bool=False, debug: int=0):        
        self.version          = __version__
        self.object_type      = "computation"
        self._job             = _job       
        self.qc_data          = qc_data
        self.software         = qc_data.software
        self.type             = qc_data.comp_type     ## Type inherited from the parent job
        self.step             = step
        self.keyword          = keyword               ## Normally blank, but it can be used to identify the computation in jobs with complex setups
        self.path             = path
        self.wf_path          = None
        self.index            = len(_job.computations)+1
        self.isregistered     = False
        self.has_update       = False
        self.is_update        = is_update
        self.origin           = None
        self.run_number       = self.set_run_number() 
        self.states           = []
        self.source           = _job.source      ## Just to simplify calling this variable 

    #####################
    ### Name of Files ###
    #####################
    def set_file_extension(self):
        if self.software == 'g16':
            inp = ".com"
            out = ".log"
            sub = ".sub"
        if self.software == 'qe':
            inp = ".input"
            out = ".out"
            sub = ".sub"
        return inp, out, sub
 
    def get_mod_filename(self, mod_item_vars: list, mod_item_vals: list, debug: int=0):
        if not hasattr(self,"filename"): self.set_filename()
        new_filename = deepcopy(self.filename)
        found = False
        for idx, mod in enumerate(mod_item_vars):
            for jdx, item in enumerate(new_filename.items):
                if debug > 2: print(f"comp.GET_MOD_FILENAME: comparing {item.variable.lower()=} and {mod.lower()=}")
                if item.variable.lower() == mod.lower():
                    item.mod_value(mod_item_vals[idx])
                    if debug > 2: print(f"comp.GET_NAME_FROM_CONFIG: modifying {mod=} in new_filename")
        return new_filename

    def set_filename(self, use_sys_name: bool=True, use_sou_name: bool=True, use_job_name: bool=True, use_step: bool=False, use_run_number: bool=True, use_spin: bool=True, debug: int=0):
        ### Here is the convention I'm using to name files. It is better not to change once computations have been submitted
        ### Uses a filename-class object, as defined below, defined as a sum of items
        if not hasattr(self,"run_number"): self.set_run_number() 
        self.filename = Filename()   ## Class defined at the end of this file
        if use_sys_name:       new_item = Filename_item("sys_name",   self.source._sys.name);  self.filename.add_item(new_item)
        if use_sou_name:       new_item = Filename_item("sou_name",   self.source.name);       self.filename.add_item(new_item)
        if use_job_name:       new_item = Filename_item("job_name",   self._job.name);         self.filename.add_item(new_item)
        if use_step:           # Only step=2 and above are printed in name 
            new_item = Filename_item("step",       self.step,'s')
            new_item.set_min_value(int(2))
            self.filename.add_item(new_item)
        if use_run_number:     new_item = Filename_item("run_number", self.run_number,'r'); self.filename.add_item(new_item)
        #if use_spin:           new_item = Filename_item("spin",       self.spin);           self.filename.add_item(new_item)
        if self.keyword != '': new_item = Filename_item("keyword",    self.keyword);        self.filename.add_item(new_item)
        return self.filename

    def set_name(self, spacer: str='_', debug: int=0):
        if not hasattr(self,"filename"): 
            if debug > 0: print("COMPUTATION.set_name: filename not found. Creating it")
            if self.step > 1: self.set_filename(use_step=True)
            else:             self.set_filename(use_step=False)
        self.name = self.filename.get_name(spacer=spacer)
        return self.name

    def set_paths(self, new_path: str=None):
        if not hasattr(self,"filename"): self.set_name()
        if new_path is not None: self.path = new_path 
        if self.path[-1] != '/': self.path += '/'
        inp, out, sub = self.set_file_extension()
        # Filenames
        self.inp_name = ''.join([self.name,inp])
        self.out_name = ''.join([self.name,out])
        self.sub_name = ''.join([self.name,sub])
        # Paths
        self.inp_path = self.path+self.inp_name
        self.out_path = self.path+self.out_name
        self.sub_path = self.path+self.sub_name
        self.wf_path = self._job.get_wf_path(keyword=self.keyword)
        self.wf_name = os.path.basename(self.wf_path) if self.wf_path is not None else None

    def check_files(self) -> None:
        if not hasattr(self,"inp_path"): self.set_paths()
        self.input_exists     = os.path.isfile(self.inp_path)
        self.output_exists    = os.path.isfile(self.out_path)
        self.subfile_exists   = os.path.isfile(self.sub_path)

        if self.input_exists:   self.input_modtime    = os.path.getmtime(self.inp_path)
        else:                   self.input_modtime    = int(0) 
        if self.output_exists:  self.output_modtime   = os.path.getmtime(self.out_path)
        else:                   self.output_modtime   = int(0) 
        if self.subfile_exists: self.subfile_modtime  = os.path.getmtime(self.sub_path)
        else:                   self.subfile_modtime  = int(0) 
        
    ##################################
    #### Update-related functions ####
    ##################################
    def check_updates(self, max_run_number: int=100, debug: int=0) -> int:
        ## Checks for updates in the computation
        self.has_update = False
        if debug > 1: print(f"COMP.CHECK_UPDATES: entering part 1: {self.has_update=}")

        ## 1-Searches in the job it is contained
        for comp in self._job.computations:
            if not hasattr(comp,"step"): comp.step = 1
            if comp.keyword == self.keyword and comp.step == self.step and hasattr(comp,"run_number"):
                if comp.run_number > self.run_number: self.has_update = True

        if debug > 1: print(f"COMP.CHECK_UPDATES: entering part 2: {self.has_update=}")
        ## 2-Checks for newer files with a similar filename in self.path
        if not self.has_update:
            inp, out, sub = self.set_file_extension()
            for rn in range(self.run_number + 1, max_run_number):
                if debug > 1: print(f"COMP.CHECK_UPDATES: in part 2, trying: {rn=}")
                mod_filename = self.get_mod_filename(list(["run_number"]),list([rn]), debug=debug)  ## This creates a new version of the filename
                mod_name     = mod_filename.get_name()
                if debug > 1: print(f"COMP.CHECK_UPDATES: in part 2, searching: {mod_name=}")
                mod_path     = mod_filename.set_path(self.path)
                mod_outfile  = ''.join([mod_path, out])
                mod_exists   = os.path.isfile(mod_outfile)
                if mod_exists: 
                    self.has_update = True
                    if debug > 0: print(f"COMP.CHECK_UPDATES: found update with {mod_name=}")
        return self.has_update

    def set_run_number(self) -> int:
        run_number = 0
        for comp in self._job.computations:               # Searches in the job it is contained
            if comp.keyword == self.keyword and comp.step == self.step and hasattr(comp,"isfinished") and hasattr(comp,"run_number"):
                if comp.run_number > run_number: run_number = comp.run_number
        run_number += 1
        return run_number

    ###################################
    #### QC_DATA-related functions ####
    ###################################
    def check_qc_data(self, inp_path: str, debug: int=0):
        from scope.classes_input import set_input_data
        old_qc_data    = deepcopy(self.qc_data)
        _, _, _, new_qc_data = set_input_data(inp_path, debug=0)
        if new_qc_data != old_qc_data: 
            if debug > 1:
                print("COMP.CHECK_QC_DATA: found different qc_data:")
                print("COMP.CHECK_QC_DATA: it may be just either (i) the addition of defaults or (ii) the addition of the states information")
                print("--- OLD QC_DATA ---")
                print(old_qc_data)
                print("--- NEW QC_DATA ---")
                print(new_qc_data)
                print("----")
                print("CHECK_QC_DATA will now update:")
            self.update_qc_data(old_qc_data, new_qc_data) 
            return True
        return False

    def update_qc_data(self, old_qc_data, new_qc_data, debug: int=0):
        """Updates and returns this Computation's QC settings.

        Uses new_qc_data and fills missing fields from old_qc_data. Keeps the
        assigned State names and any settings required by job_setup. When
        self.is_update is True, it also keeps the settings chosen for the retry.
        For QE, SCF recoveries keep their verbosity and adaptive mixing also
        keeps its electronic convergence threshold and BFGS tightening factor.
        Run 1 of a new rep_opt step takes the incoming SCF settings, including
        the eigensolver, mixing parameters, iteration limit and verbosity.
        """
        ## Updates qc_data
        self.qc_data          = new_qc_data
        self.software         = new_qc_data.software

        ## Retains old settings only when absent from the incoming data.
        self.qc_data         += old_qc_data

        # Job setup and continuation creation assign each computation's States.
        for setting in ['istate','fstate']:
            if hasattr(old_qc_data,setting): self.qc_data._mod_attr(setting,getattr(old_qc_data,setting))

        # Finite-difference computations always request forces from an SCF.
        if self._job.job_setup == 'findiff':
            self.qc_data._mod_attr('print_forces',old_qc_data.print_forces)
            self.qc_data._mod_attr('comp_type', 'scf')
        self.type             = self.qc_data.comp_type

        # Restores stored recovery settings after merging the incoming QC settings.
        keep_settings = set()
        if self.is_update and self.software == 'qe':
            keep_settings = {'mix_beta','mix_mode','mix_ndim','elec_maxstep','diagonalization'}
            origin = getattr(self,'origin',None) or ''
            if origin.startswith('qe_scf_recovery_'):
                keep_settings.add('verbosity')
            if origin == 'qe_scf_recovery_adaptive_mixing':
                keep_settings.update(['elec_conv','upscale'])
        elif self.software == 'g16':
            if self.is_update: keep_settings.add('fctype')
            if self.type == 'opt' and self._job.job_setup == 'find_minimum':
                from scope.software.gaussian.g16_recovery import get_g16_minimum_search_settings
                # The cycle also applies to its first run, which has is_update=False.
                keep_settings.update(get_g16_minimum_search_settings(self.step))
        for setting in keep_settings:
            if hasattr(old_qc_data,setting): self.qc_data._mod_attr(setting,getattr(old_qc_data,setting))
            # Older QE inputs always used Davidson diagonalization.
            elif setting == 'diagonalization': self.qc_data._mod_attr(setting,'david')

        # If changes were made to qc_data, the parent System is marked for saving.
        if self.qc_data != old_qc_data: 
            self._job._workflow._branch._system.should_save = True

        # Returns the updated qc_data
        return self.qc_data

    ##################################
    #### Output-related functions ####
    ##################################
    def create_output(self, debug: int=0):
        if not hasattr(self,'output_lines'): self.read_lines()
        ## Gaussian Computations
        if   self.software == 'g16': 
            from scope.software.gaussian.g16_output import G16_output
            allowed_types = ['specie']
            assert self.source.object_type in allowed_types
            self.output = G16_output(self.output_lines, self)
        ## Quantum Espresso Computations
        elif self.software == 'qe':  
            from scope.software.quantum_espresso.qe_output import QE_output
            allowed_types = ['specie', 'cell']
            assert self.source.object_type in allowed_types
            self.output = QE_output(self.output_lines, self)
        else: print(f"COMPUTATION.CREATE_OUTPUT: Output of {comp.software} computationss is not implemented."); return None
        return self.output 

    def delete_output(self) -> None:
        if hasattr(self,"output"): delattr(self,"output")

    def read_lines(self, flat: bool=True) -> None:        
        if not hasattr(self,"output_exists"): self.check_files()
        if self.output_exists: self.output_lines = read_lines_file(self.out_path, flat=flat)
        else:                  self.output_lines = []

    def delete_lines(self) -> None:
        if hasattr(self,"output_lines"): delattr(self,"output_lines")
        #self.output_lines = []

    #################################
    #### State-related functions ####
    #################################
    def add_state(self, state):
        if not hasattr(self,'states'): self.states = []
        found = False
        for st in self.states:
            if state.name == st.name: found = True
        if not found: self.states.append(state)

    def verify_state(self, name, target: str='opt'):
        found, state = self.source.find_state(name)
        if not found: return False
        #if not found: return None
        if target == 'opt':
            if hasattr(state,'coord') and hasattr(state,'labels'): return True
        else: 
            print("COMPUTATION.VERIFY STATE: target not implemented")
            return False 

    ######################################
    #### Submission-related functions ####
    ######################################
    def check_submission_status(self, environment: object, debug: int=0) -> None:
        if not hasattr(self,"name"): self.set_name() 
        key = self.name
        self.isrunning = environment.check_submitted(job_name=key, debug=debug)
        
    def add_submission_init(self, nprocs: int, queue: object) -> None:
        self.nprocs                = nprocs
        self.submission_queue      = queue.name
        self.submission_user       = queue._environment.user
        ## self.job_id is retrieved in self.submit

    def add_registration_data(self, user: str=set_user()) -> None:
        self.registration_time     = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        self.registration_user     = user
            
    ###################################
    #### Execute-related functions ####
    ###################################
    def store(self, debug: int=0) -> None:
        ### This function should be connected with the new environment.storage variable
        import shutil
        if self.output_exists: new_out_path= self.out_path+'_part'
        shutil.move(self.out_path, new_out_path)
        if debug > 0: print(f"COMPUTATION.STORE: Moved {self.out_path} to {new_out_path}")

###########################################
    def submit(self, environment: object, want_job_id: bool=False, debug: int=0) -> None:
        """Submits the job file to the scheduler from the computation folder.

        Raises SubmissionError when the submit command fails (sbatch or qsub exits
        non-zero, e.g. a partition the account cannot use or a missing wall time).
        The scheduler's output is printed either way.
        """
        currdir = os.getcwd()
        ## Goes to path. Otherwise subprocess will fail
        os.chdir(self.path)
        try: self._submit(environment, want_job_id=want_job_id, debug=debug)
        except SubmissionError:
            ## The refused job file (wrong queue, no --time…) is set aside as <name>.refused: the next run writes a new one, also with overwrite_inputs=False.
            if os.path.isfile(self.sub_name): os.replace(self.sub_name, self.sub_name + ".refused")
            raise
        finally: os.chdir(currdir)  ## We go back to the original directory, also when the submission fails

    def _submit(self, environment: object, want_job_id: bool=False, debug: int=0) -> None:
        self.submit_failed = False
        ## If job_id is selected. Tries to get it and store it. Else, it just runs
        if not want_job_id:
            res = subprocess.run(['bash','-c', f"{environment.commands['submit']} {self.sub_name}"], capture_output=True, text=True)
            if res.stdout: print(res.stdout, end='')
            if res.stderr: print(res.stderr, end='')
            self.job_id = None
            if res.returncode != 0:
                self.submit_failed = True
                why = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
                raise SubmissionError(f"COMPUTATION.SUBMIT: submission failed for {self.sub_name}:\n{why}", why)
        else:

            ### ALL below should go to environment
            res  = run_command(f"{environment.commands['submit']} {self.sub_name}")
            if not res.ok:
                self.submit_failed = True
                raise SubmissionError(f"COMPUTATION.SUBMIT: Submission Failed: \n{res.command}\n{res.stderr}", res.stderr.strip() or f"exit code {res.returncode}")
            text = res.stdout.rstrip().splitlines()[0]

            if environment.management_type == "sge":
                blocks = text.split()
                if len(blocks) == 7 and blocks[2].isdigit() and blocks[6] == 'submitted':   
                    self.job_id = int(blocks[2])
                    print(f"COMPUTATION.SUBMIT: job submitted with job_id: {self.job_id}")
                else:
                    print(f"COMPUTATION.SUBMIT: job submitted with unknown job_id. Blocks: {blocks}")
                    self.job_id = None

            elif environment.management_type == "slurm":
                blocks = text.split()
                if len(blocks) == 4 and blocks[3].isdigit() and blocks[0] == 'Submitted':   
                    self.job_id = int(blocks[3])
                    print(f"COMPUTATION.SUBMIT: job submitted with job_id: {self.job_id}")
                else:
                    print(f"COMPUTATION.SUBMIT: job submitted with unknown job_id. Blocks: {blocks}")
                    self.job_id = None

###########################################
    def prepare_input(self, overwrite: bool=False, debug: int=0) -> str:
        """Writes or reuses the input file and returns its path.

        Uses the Computation's current QC settings and any resources already
        assigned to it. Overwrites an existing input only when requested.
        """
        self.check_files()
        if self.input_exists and not overwrite: return self.inp_path

        if debug > 0: print('COMPUTATION.PREPARE_INPUT: Creating input file')
        if self.software == 'g16':
            from scope.software.gaussian.g16_input import gen_g16_input
            gen_g16_input(self, debug=debug)
        elif self.software == 'qe':
            from scope.software.quantum_espresso.qe_input import gen_qe_input
            gen_qe_input(self, debug=debug)
        else:
            raise ValueError(f'COMPUTATION.PREPARE_INPUT: Unsupported software {self.software!r}')
        return self.inp_path

    def run(self, environment: object, options: object, debug: int=0) -> None:
        from scope.software.quantum_espresso.qe_input    import gen_qe_subfile
        from scope.software.gaussian.g16_input           import gen_g16_subfile

        ## 0-Checks that Resources are available
        if options.want_submit: sent_procs, sent_jobs = environment.get_user_requested(debug=debug)
        else:                   sent_procs = 0; sent_jobs = 0
        if sent_procs >= environment.max_procs or sent_jobs >= environment.max_jobs:
            if debug > 0: print(f"    Over maximum jobs/cores reached")
            return None

        ## 1-Gets Resources
        if options.want_submit:
            if debug > 0: print(f"COMPUTATION.RUN: Getting Resources for submission")
            askqueue = environment.get_best_queue(debug=debug)
            askprocs = environment.requested_procs 

            if debug == 1:  print(f"COMPUTATION.RUN: Found: {askprocs} processors and {askqueue.name} queue for submission")
            elif debug > 1: 
                print(f"COMPUTATION.RUN: Found: {askprocs} processors")
                print(f"COMPUTATION.RUN: Found Queue: {askqueue}")

            ## 1.1-Adds Resources
            self.add_submission_init(nprocs=askprocs, queue=askqueue)
            ## 1.2-Creates Files
            self.prepare_input(overwrite=options.overwrite_inputs, debug=debug)
            if not self.subfile_exists or options.overwrite_inputs:
                #if debug > 0: print(f"COMPUTATION.RUN: Creating Submission File")
                if self.software == 'g16':  gen_g16_subfile(self, queue=askqueue, module=environment.g16_module, procs=askprocs, savechk=False, launcher=getattr(environment, 'g16_launcher', None), debug=debug)
                elif self.software == 'qe': gen_qe_subfile(self, queue=askqueue, module=environment.qe_module, procs=askprocs, launcher=getattr(environment, 'qe_launcher', None), debug=debug)

        ## 2-If output exists, prompts for registration
        if self.output_exists and not self.isregistered:
            print(f"    Output file Found Pending to be REGISTERED")
            print(f"    {self.out_path}")
            print(f"    ")

        ## 3-Evaluates Submission
        if options.want_submit:
            can_submit = True
            ## 3.1-Evaluates if output exists
            if self.output_exists and not options.overwrite_logs:
                can_submit = False
                if debug > 0: print("Output exists and not overwriting logs")

            ## 3.2-Evaluates if output is running, or ignores it if user sets options.ignore_submitted
            if can_submit and not options.ignore_submitted:
                self.check_submission_status(environment)   ### retrieves self.isrunning
                if self.isrunning:
                    can_submit = False
                    if debug > 0: print("Job already running")

            ## 3.3-Submits if possible
            if can_submit:
                self.submit(environment, debug=debug)

###########################################
    def register(self, debug: int=0) -> None:
        if debug > 0: print(f"COMP.REGISTER: Registering Computation with Job Name: {self._job.name}")
       
        ## Checks whether the output file exists:
        if not hasattr(self,"output_exists") or not hasattr(self,"output_modtime"): self.check_files()

        ## If so, it reads the lines under 2 conditions: 
        if self.output_exists:
            # 1-If lines have never been read: 
            if not hasattr(self,"output_lines"):                                                         self.read_lines()
            # 2-If the output file has been modified since job was last registered
            elif hasattr(self,"output_lines") and os.path.getmtime(self.out_path) > self.output_modtime: self.read_lines()

        ## 0-Creates Output, the object that will contain the parsing of data
        self.create_output(debug=debug)

        ## 1-Registration of General Attributes 
        reg_general(self, debug=debug)     # Gives self.isfinished, self.elapsed_time and self.status. It always works
     
        if not self.isfinished or self.status == "aborted":
            ## Retry with reading lines
            self.delete_output()
            self.read_lines()
            self.create_output(debug=debug)
            reg_general(self, debug=debug)  

        ## 2-Registration of Energy 
        worked = reg_energy(self, debug=debug)      # Store evaluated energy on this attempt and its final State.

        ## 3-Registration of Optimization, Frequency and TD/TDA Tasks 
        opt_keywords = ['relax', 'vc-relax', 'opt', 'ts']
        if self.type in opt_keywords:
            worked = reg_optimization(self, debug=debug)
        elif self.type == 'freq': 
            worked = reg_frequencies(self, witheigen=False, debug=debug)
        elif self.type in ['td', 'tda']: 
            worked = reg_excited_states(self, debug=debug)

        ## 4-Wraps Up
        if worked:
            self.isregistered = True
            self._job._workflow._branch._system.should_save = True
            self.add_registration_data()
            if self._job.job_setup == 'findiff': self._job._findiff_signature = None
            self.delete_lines()   ## Output lines are deleted to save disk
            self.delete_output()  ## Output Object too, since it also stores output lines
        elif self.status == 'no_scf_convergence':
            missing = "No complete optimization geometry" if self.type in opt_keywords else "No complete results"
            print(f"COMP.REGISTER: {self.out_path} --> SCF did not converge. {missing} to register.")
        else: 
            print(f"COMP.REGISTER: Registration didn't work for: {self.out_path}")

        return worked

###########################################
    def __repr__(self) -> None:
        to_print  = f'---------------------------------------------------\n'
        to_print +=  '   >>> >>> >>> >>> COMPUTATION                     \n'
        to_print += f'---------------------------------------------------\n'
        to_print += f' Source Type           = {self.source.object_type}\n'
        to_print += f' Source sub-Type       = {self.source.object_subtype}\n'
        to_print += f' Branch Name           = {self._job._workflow._branch.name}\n'
        to_print += f' Workflow Name         = {self._job._workflow.name}\n'
        to_print += f' Job Name              = {self._job.name}\n'
        to_print += f' Job Type              = {self._job.type}\n'
        to_print += f'---------------------------------------------------\n'
        if hasattr(self,"istate"): to_print += f' Initial State         = {self.istate}\n'
        else:                      to_print += f' Initial State         = {self._job.istate}\n'
        if hasattr(self,"fstate"): to_print += f' Final State           = {self.fstate}\n'
        else:                      to_print += f' Final State           = {self._job.fstate}\n'
        to_print += f' Comp software         = {self.software}\n'
        to_print += f' Comp index            = {self.index}\n' 
        to_print += f' Comp step             = {self.step}\n' 
        to_print += f' Comp run_number       = {self.run_number}\n' 
        if self.keyword != '': to_print += f' Comp keyword          = {self.keyword}\n' 
        to_print += f' Comp inp_path         = {self.inp_path}\n' 
        to_print += f' Comp out_path         = {self.out_path}\n' 
        to_print += f' Comp isregistered     = {self.isregistered}\n' 
        if self.isregistered: to_print += f' Comp isgood           = {self.isgood}\n' 
        if self.isregistered: to_print += f' Comp isfinished       = {self.isfinished}\n' 
        if self.isregistered: to_print += f' Comp elapsed_time     = {self.elapsed_time} seconds\n' 
        if hasattr(self,"output"): to_print += f' Has OUTPUT            = YES\n'
        else:                      to_print += f' Has OUTPUT            = NO\n'
        to_print += '\n'
        return to_print

def get_attempt_number(comp: object, origin: str, debug: int=0) -> int:
    """Returns the next recovery attempt number for an origin in a continuation chain.

    Counts matching origins in comp._job.computations with the same keyword
    and step and run_number <= comp.run_number. Includes the current
    Computation when its origin matches. Untagged Computations do not count.
    This is logical creation order, not submission or execution chronology;
    resubmitting a Computation does not consume another attempt.

    Parameters:
        comp (object): Current Computation, attached to its Job.
        origin (str): Recovery identifier, such as 'g16_ts_recovery_standard'.
        debug (int): Verbosity level.

    Returns:
        int: One plus the matching count; 1 identifies the first recovery attempt.
    """
    attempt_number = 1
    for candidate in comp._job.computations:
        # Computations without origin
        if getattr(candidate,'origin',None) != origin:
            continue
        # Computations with other keywords or step numbers
        if candidate.keyword != comp.keyword or candidate.step != comp.step:
            continue
        # Computations with a later run_number
        if candidate.run_number > comp.run_number:
            continue
        attempt_number += 1
    if debug > 0: print(f'GET_ATTEMPT_NUMBER: {origin}: next attempt {attempt_number}, step={comp.step}, keyword={comp.keyword!r}')
    return attempt_number


##############################################################
### FILENAME Class to facilitate controling the file names ###
##############################################################
class Filename(object):
    """
    Represents a structured filename assembled from reusable items.

    Attributes:
        typ (str):                      Filename object type.
        items (list):                   Ordered filename components.

    Methods:
        add_item():                     Appends a filename component.
        get_name():                     Builds the final filename string.
        set_path():                     Joins the filename with a directory.
    """
    def __init__(self):
        self.typ      = 'name_global'
        self.items    = []
    
    def add_item(self, item):    
        if isinstance(item, Filename_item): self.items.append(item)

    def get_name(self, spacer: str='_', prefix: str='', suffix: str=''):
        self.name     = ''
        for idx, i in enumerate(self.items):
            if idx == 0: self.name += str(prefix)
            self.name += i.format()
            if idx == len(self.items)-1: self.name += str(suffix)
            else:                        
                if i.format() != '': self.name += spacer 
        return self.name

    def set_path(self, path: str=os.getcwd()): 
        if not hasattr(self,"name"): self.get_name()
        if path[-1] != '/': path += '/'
        self.path = path + self.name 
        return self.path

    def __repr__(self) -> None:
        to_print = ''
        for it in self.items:
            to_print += f'{str(it.variable)}: {str(it.value)}, Format: {it.format()}\n'
        return to_print

#######################
class Filename_item(object):
    """
    Represents one formatted component of a computation filename.

    Attributes:
        object_type (str):              Object category (`"Filename_item"`).
        variable (str):                 Semantic role of the item.
        value:                          Stored value.
        prefix (str):                   Optional prefix added when formatted.

    Methods:
        set_min_value():                Sets a minimum value for printing.
        mod_value():                    Updates the stored value.
        format():                       Returns the formatted filename fragment.
    """
    ## Simple object to create filenames for computation files: input, output and submission
    def __init__(self, variable: str, value, prefix: str=''):
        self.object_type      = 'Filename_item'
        self.variable         = variable
        self.value            = value
        try:    self.value    = literal_eval(value)
        except: self.value    = value
        self.prefix           = prefix 

    def set_min_value(self, min_value):
        self.min_value        = min_value

    def mod_value(self, new_value):
        try:    self.value    = literal_eval(new_value)
        except: self.value    = new_value
        return self.value

    def format(self):
        to_print = ''
        if (type(self.value) == int or type(self.value) == float) and hasattr(self,"min_value"):
            if self.value >= self.min_value:
                if self.prefix != '': to_print += f'{self.prefix}'
                to_print += f'{str(self.value)}'
        else:
            if self.prefix != '': to_print += f'{self.prefix}'
            to_print += f'{str(self.value)}'
        return to_print

    def __repr__(self) -> None:
        to_print = ''
        if type(self.value) == int or type(self.value) == float:
            if hasattr(self,"min_value"):
                if self.value >= self.min_value:
                    if self.prefix != '': to_print += f'{self.prefix}'
                    to_print += f'{str(self.value)}'
        else:
            if self.prefix != '': to_print += f'{self.prefix}'
            to_print += f'{str(self.value)}'
        return to_print

    def __add__(self,other) -> None:
        if not isinstance(other, type(self)): return self
        return str(self.format()+other.format())
