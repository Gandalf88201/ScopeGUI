import os
import subprocess
import numpy as np
import tempfile
from dataclasses         import dataclass
from pathlib             import Path
from scope.classes_queue import Queue 
from scope.read_write    import read_user_input, input_with_default, configure_path_completion
from scope.read_write    import save_to_config, load_config 

###################
### ENVIRONMENT ###
###################
class Environment(object):
    """
    Represents the execution environment used by SCOPE.

    The class stores scheduler, queue, software, and path information needed to
    run computations locally or on HPC systems.

    Attributes:
        object_type (str):              Object category (`"environment"`).
        name (str):                     Name of the environment.
        user (str):                     Current OS user.
        group (str):                    Current OS group.
        available_queues (list):        Queues discovered for this environment.
        selected_queues (list):         Queues selected for submission.
        method (str):                   Queue scoring strategy.
        time_limit (int | float | None): Task wall time in minutes, including fractional minutes. None uses the queue limit.
        job_array_max_size (int | None): Cluster-wide limit on elements per job array, when available.
        software_checks (dict):         Most recent static checks of configured software modules.
        qe_launcher (str):              Preferred QE MPI launcher, configurable by the user.
        g16_launcher (str):             Gaussian driver command (normally 'g16').

    Methods:
        set_scheduler():                Detects and stores the active scheduler.
        set_commands():                 Builds scheduler command templates.
        set_queues():                   Collects and configures available queues.
        update_queue_settings():        Collects missing queue settings or explicitly refreshes them.
        set_paths():                    Stores shared project paths.
        set_software():                 Sets software modules for Gaussian16 and Quantum Espresso 7.0.
        check_software():               Inspects configured modules without launching computations.
        get_best_queue():               Selects the best queue for submission.
        get_user_requested():           Summarizes requested jobs and CPUs.
        check_submitted():              Checks whether a job is already queued.
    """
    def __init__(self, name: str):
        self.object_type            = "environment"
        self.name                   = name
        self.user                   = set_user()
        self.group                  = set_group()
        self.available_queues       = [] 
        self.selected_queues        = [] 
        self.method                 = 'weighted'

    ######
    def set_scheduler(self):
        """
        Detects the scheduler available on the current machine.

        Returns:
            str: Detected scheduler (`"sge"`, `"slurm"`, or `"local"`).
        """
        print("\t------------------------------------------------------------")
        print("\t Setting Scheduler:")
        print("\t------------------------------------------------------------")
        ### Decision ###
        if is_sge_active() and not is_slurm_active():   self.scheduler = "sge"
        elif not is_sge_active() and is_slurm_active(): self.scheduler = "slurm"
        elif is_sge_active() and is_slurm_active():     
            print("\tENV.SET_SCHEDULER: Both SGE and SLURM schedulers were detected.")
            message = f"\tENV.SET_SCHEDULER: Please, introduce the primary one: [sge/slurm] "
            self.scheduler = read_user_input(message=message, rtext_options=["sge", "slurm", "SGE", "SLURM"])
        else: 
            print("\tENV.SET_SCHEDULER: Could not recognise the Scheduler")
            print("\tENV.SET_SCHEDULER: Assuming this is a local computer")
            print("\tENV.SET_SCHEDULER: If this is a computation cluster with SLURM or SGE, please report bug")
            self.scheduler = "local"
            return self.scheduler
        print(f"\tScheduler set to {self.scheduler}")
        if self.scheduler == 'sge': 
            print(f"\t SCOPE has partial compatibility with the SGE Scheduler.")
            print(f"\t SGE is rare, so it is difficult to test.")
            print(f"\t Please report any issues you encounter. Thanks")
        print("")
        return self.scheduler

    ######
    def set_commands(self):
        """
        Stores the scheduler commands used by this environment.
        """
        if not hasattr(self,"scheduler"): self.set_scheduler()
        if self.scheduler == "slurm":
            string_squeue = str('"%.10i %.9P %.50j %.12u %.2t %.12M %.5C %.3D %R"')
            self.commands = {
                "get_user_usage"   : f'squeue -o {string_squeue}',
                "get_user_waiting" : f'squeue -o {string_squeue} | grep {self.user} | grep " PD "',
                "check_job"        : 'squeue -o "%.60j %.12u"',
                "submit"           : 'sbatch',
                "get_queues"       : 'sinfo',}
        elif self.scheduler == "sge":
            self.commands = {
                "get_user_usage"     : 'qstat',
                "get_user_waiting"   : 'qstat -f | grep " qw "',
                "check_job"          : 'qstat -xml | grep JB_name',
                "submit"             : 'qsub',
                "get_queues"         : 'qconf -sql',}
                #"get_queues"        : 'qstat -g c',} ## this could also be interesting for the future
        else:
            self.commands = {
                "get_user_usage"     : None,
                "get_user_waiting"   : None,
                "check_job"          : None,
                "submit"             : None,
                "get_queues"         : None,}

    ######
    def test_scheduler(self):
        ## This is a function to test the commands of the environment
        if not hasattr(self,"scheduler"): self.set_scheduler()
        if not hasattr(self,"commands"):  self.set_commands()
        if   self.scheduler == 'slurm': 
            checks = {"squeue": 'squeue --version', "sbatch": 'sbatch --help', "squeue_format": 'squeue -o "%.10i %.9P %.50j"'}
        elif self.scheduler == 'sge': 
            checks = {"qstat_version": "qstat -help","qhost": "qhost","qstat_basic": "qstat"}
        else: return None

        print(f"------------------------------------------")
        print(f"Testing Scheduler Commands") 
        print(f"------------------------------------------")

        ## Tests generic commands
        for name, cmd in checks.items():
            res = run_command(cmd)
            if not res.ok: print(f"Check ({name}): FAILED")
            else:          print(f"Check ({name}): OK")

        ## Tests actual commands
        for name, cmd in self.commands.items():
            if name == 'submit':           continue ## Some commands imply a grep, for which res.ok being false might be fine
            if name == 'get_user_waiting': continue
            if name == 'check_job':        continue
            res = run_command(cmd)
            if not res.ok: print(f"Check ({name}): FAILED")
            else:          print(f"Check ({name}): OK")

        ## Tests submission options
        script = write_test_job(self.scheduler)
        try:
            if   self.scheduler == 'slurm': res = run_command(f"sbatch --test-only {script}")
            elif self.scheduler == 'sge':   
                res = run_command(f"qsub -dryrun {script}")                # First Option 
                if not res.ok: res = run_command(f"qsub -verify {script}") # Second Option
            if res.ok: print("Check directives: OK")
            else:      print("Check directives: FAILED")
        finally:
            script.unlink(missing_ok=True)

    ######
    def read_user_queue_list(self, line, debug: int=0):
        """
        Selects queues from a comma-separated user input string.

        Parameters:
            line (str):                  Comma-separated queue names.
            debug (int):                 Verbosity level.

        Returns:
            None
        """
        ## Function to digest the queue names assuming that the user could use strange formats
        ## Each requested name selects ONE queue: the one with that exact name, else the one with that alias (alter_name).
        ## Only when neither exists is a similar name offered; accepting it selects that queue without renaming it.
        list_of_user_q = line.strip().split(",")
        if debug > 0: print(f"ENV.READ_USER_QUEUE_LIST: received {list_of_user_q}")
        for user_q in list_of_user_q:
            if debug > 0: print(f"ENV.READ_USER_QUEUE_LIST: trying to make '{user_q}' available. Searching in list of env.available_queues")
            user_q = user_q.strip()
            if not user_q: continue
            q = match_queue(self.available_queues, user_q)
            if q is not None:
                q.select_queue()
                continue
            found = False
            for q in self.available_queues:
                if user_q in q.name or q.name in user_q:
                    if not interactive():                                  ## a run without a terminal (GUI, batch): nobody can answer
                        print(f"ENV.READ_USER_QUEUE_LIST: requested queue '{user_q}' is not a queue of this environment (a similar one is '{q.name}'); not selected")
                        found = True
                        break
                    message = f"Found Similar queue as the one you requested. Is {q.name} your selection: {user_q} Y/N "
                    tmp = read_user_input(message=message, rtext_options=["Y", "N", "y", "n"])
                    if tmp == "Y" or tmp == 'y':
                        q.select_queue()                                   ## Queue.select_queue takes no debug argument
                        found = True
                        break
            if not found: print(f"ENV.READ_USER_QUEUE_LIST: requested queue '{user_q}' was not found")

    ######
    def read_job_specs(self, content: str, isfile: bool=True, debug: int=0):
        """Applies an input's resource settings; omitted time_limit resets the queue-limit fallback."""
        from scope.classes_input import set_environment_data
        if not hasattr(self,"available_queues"): print("ENV.READ_JOB_SPECS: please run 'user_queue_preferences' first in the environment class"); return None
        local_env = set_environment_data(content, isfile=isfile, debug=debug)
        if debug > 0: print("ENV.READ_JOB_SPECS: reading data:", local_env)
        self.added_attr = {}
        for d in dir(local_env):
            ## General Attributes
            if d[0] != '_' and not callable(getattr(local_env,d)) and d != "dct" and d != "type" and d != "queues" and d != "queue":
                at1 = getattr(local_env,d)
                if debug > 0: print(f"ENV.READ_JOB_SPECS: adding key={d}, value={at1}")
                self._add_attr(d,at1)
                self.added_attr[d] = at1 
            ## Queues are selected
            elif d == "queues" or d == "queue":
                at1 = getattr(local_env,d)
                self.read_user_queue_list(at1, debug=debug)
        return self.added_attr

    ######
    def read_job_array_max_size(self, debug: int=0) -> int | None:
        """Reads and stores the scheduler's cluster-wide array size limit.

        Returns zero when Slurm disables arrays. Returns None if the limit is
        unavailable or SGE places no limit on the number of tasks per array.
        """
        self.job_array_max_size = None
        if self.scheduler == 'slurm':
            result = run_command('scontrol show config')
            if result.ok:
                settings = {key.strip(): value.strip() for key, _, value in (line.partition('=') for line in result.stdout.splitlines())}
                size = settings.get('MaxArraySize','')
                if size.isdigit(): self.job_array_max_size = int(size)
                for parameter in settings.get('SchedulerParameters','').split(','):
                    key, _, value = parameter.strip().partition('=')
                    if key == 'max_array_tasks' and value.isdigit() and self.job_array_max_size is not None:
                        self.job_array_max_size = min(self.job_array_max_size,int(value))
                        break
        elif self.scheduler == 'sge':
            result = run_command('qconf -sconf')
            if result.ok:
                settings = dict(line.split(None,1) for line in result.stdout.splitlines() if len(line.split(None,1)) == 2)
                size = settings.get('max_aj_tasks','').strip()
                if size.isdigit(): self.job_array_max_size = int(size) or None

        if debug > 0: print(f'ENV.READ_JOB_ARRAY_MAX_SIZE: {self.job_array_max_size}')
        return self.job_array_max_size

    ######
    def get_mqueues(self, debug: int=0):
        """
        Retrieves queue objects from the active scheduler.

        Parameters:
            debug (int):                 Verbosity level.

        Returns:
            list: List of discovered queues
        """
        if not hasattr(self,"commands"): self.set_commands()
        self.mqueues = []

        ## Execute Command
        res = run_command(self.commands["get_queues"])
        if not res.ok: raise RuntimeError(f"ENV.GET_MQUEUES: {res.command} failed:\n{res.stderr}")
        text = res.stdout.splitlines()

        ## Parse for SGE ##
        if not hasattr(self,"scheduler"): self.set_scheduler()
        if self.scheduler == "sge": 
            for idx, line in enumerate(text):
                name = line.split()[0] 
                res2 = run_command(f"qstat -f | grep {name}")
                exists = name in res2.stdout
                if exists: 
                    # Add queue
                    text2 = res2.stdout.rstrip().splitlines()
                    new_queue = Queue(name, self)
                    new_queue.update_settings(debug=max(debug-1,0))
                    self.add_mqueue(new_queue) 

        ## Parse for SLURM ##
        elif self.scheduler == "slurm": 
            for idx, line in enumerate(text):
                if idx > 0 and len(line.split()) == 6: 
                    name, avail, time_limit, num_nodes, state, name_nodes = line.split()
                    new_queue = Queue(name, self, avail=avail, time_limit=time_limit, state=state)
                    if new_queue.name not in [queue.name for queue in self.mqueues]: new_queue.update_settings(debug=max(debug-1,0))
                    self.add_mqueue(new_queue) 
                    ## Note: It should be possible to get the queue memory or mem-per-cpu doing: "sinfo -o "%15N %10c %10m  %25f %10G""
        else: print("ENV.GET_MQUEUES: SLURM or SGE were not detected. Assuming this is a local computer")
        return self.mqueues

    ######
    def update_queue_settings(self, force: bool=False, debug: int=0) -> bool:
        """Collects missing settings for known queues, including older Environments.

        force=True refreshes settings even when already collected. Queues shared
        between lists are queried once. Saving the Environment retains updates.

        Returns:
            bool: Whether settings were retrieved for every known queue.
        """
        queues = []
        for name in ('mqueues','available_queues','selected_queues'):
            for queue in getattr(self,name,[]):
                if all(queue is not other for other in queues): queues.append(queue)
        results = [queue.update_settings(force=force,debug=max(debug-1,0)) for queue in queues]
        return bool(results) and all(results)

    def add_mqueue(self, new_queue: object):
        if new_queue.name not in list(q.name for q in self.mqueues): 
            self.mqueues.append(new_queue)
        else: 
            for q in self.mqueues:
                if q.name == new_queue.name: q += new_queue

    def find_queue(self, queue_name: str):
        """(True, queue) for the queue named queue_name (an exact name wins over another queue's alias), else (False, None)."""
        if not hasattr(self,"mqueues"): raise ValueError(f"Queues have not been initialized for this environment. Run self.get_mqueues()")
        q = match_queue(self.mqueues, queue_name)
        return (q is not None), q

    def make_queue_available(self, queue_name: str):
        found, q = self.find_queue(queue_name)
        if found and q not in self.available_queues: self.available_queues.append(q)
        if not found: print(f"ENV.MAKE_QUEUE_AVAILABLE: queue {queue_name} not found")

    def select_queue(self, queue_name: str):
        found, q = self.find_queue(queue_name)
        if found and q not in self.selected_queues: self.selected_queues.append(q)
        if not found: print(f"ENV.SELECT_QUEUE: queue '{queue_name}' not found")

    def save(self, filepath=None):
        from scope.read_write import save_binary
        if      filepath is None and hasattr(self,"filepath"):          pass
        elif    filepath is not None and hasattr(self,"filepath"):      self.filepath = filepath
        elif    filepath is not None and not hasattr(self,"filepath"):  self.filepath = filepath
        else:   self.filepath = os.path.abspath(str(f"./scope_env_{self.name}.npy"))
        # Saves path in config file 
        save_to_config({f"env_{self.name}_filepath": self.filepath})
        # Saves as binary
        save_binary(self, self.filepath)

##################
## Running Jobs ##
##################
    def get_user_requested(self, debug: int=0):
        self.get_user_waiting(debug=debug)
        self.get_user_running(debug=debug)
        self.user_requested_cpus = self.user_waiting_cpus + self.user_running_cpus
        self.user_requested_jobs = self.user_waiting_jobs + self.user_running_jobs
        return self.user_requested_cpus, self.user_requested_jobs

    def get_user_waiting(self, debug: int=0):
        if not hasattr(self,"commands"): self.set_commands()
        self.user_waiting_cpus = int(0)
        self.user_waiting_jobs = int(0)

        res = run_command(self.commands["get_user_waiting"])
        if res.ok: text = res.stdout.rstrip().splitlines()
        else:      return self.user_waiting_cpus, self.user_waiting_jobs

        ## SGE clusters
        try:
            if self.scheduler == "sge":
                for line in text:
                    blocks = line.split()
                    if len(blocks) == 8:
                        if blocks[4] == 'qw':
                            self.user_waiting_cpus  += int(blocks[7])
                            self.user_waiting_jobs  += 1
            elif self.scheduler == "slurm":
                for line in text:
                    blocks = line.split()
                    if len(blocks) == 9:
                        if blocks[4] == 'PD':
                            self.user_waiting_cpus  += int(blocks[6])
                            self.user_waiting_jobs  += 1
        except Exception as exc:
            self.user_waiting_cpus = int(0)
            self.user_waiting_jobs = int(0)

        return self.user_waiting_cpus, self.user_waiting_jobs

    ######
    def assign_waiting_jobs(self, debug: int=0):
        if not hasattr(self,"commands"): self.set_commands()
        self.jobs_assigned = []
        self.jobs_pending  = []
        ### Retrieve all waiting jobs
        res = run_command(self.commands["get_user_waiting"])
        if not res.ok: 
            print(f"ENV.ASSIGN_WAITING_JOBS: failure retrieving waiting jobs")
            print(f"ENV.ASSIGN_WAITING_JOBS: likely due to no jobs in queue")
            text = []
        else: text = res.stdout

        ### Save all their job_ids
        all_job_id = []   # This will store all job_ids that are going to be parsed now

        ## SGE clusters
        if self.scheduler == "sge":
            for line in text:
                blocks = line.split()
                if len(blocks) == 8:
                    if blocks[4] == 'qw':
                        job_id = int(blocks[0])
                        if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: job {job_id} might go to pending")
                        all_job_id.append(job_id)
                        if job_id not in self.jobs_assigned and job_id not in self.jobs_pending: 
                            self.jobs_pending.append(job_id)
                            if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: pending job: {job_id}")

        ## SLURM clusters
        elif self.scheduler == "slurm":
            for line in text:
                blocks = line.split()
                if len(blocks) == 9:
                    if blocks[3] == self.user and blocks[4] == 'PD':
                        job_id = int(blocks[0])
                        if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: job {job_id} might go to pending")
                        all_job_id.append(job_id)
                        if job_id not in self.jobs_assigned and job_id not in self.jobs_pending: 
                            self.jobs_pending.append(job_id)
                            if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: pending job: {job_id}")

        ### Assign pending jobs
        for jp in self.jobs_pending[:]: 
            if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: evaluating pending job: {jp}")

            if self.scheduler == "sge":
                # Find Queue
                res2   = run_command(f"qstat -j {jp} | grep 'hard_queue_list'")
                if not res2.ok: raise RuntimeError(f"ENV.ASSIGN_WAITING_JOBS: {res2.command} failed:\n{res2.stderr}")
                text2  = res2.stdout.rstrip().splitlines()[0]
                blocks = text2.split()
                if len(blocks) == 2:
                    q_name = text2.split()[1]
                    for aq in self.available_queues: 
                        if q_name == aq.name or q_name == aq.alter_name:
                            if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: pending job: {jp}. queue found: {aq.name}")
                            if not hasattr(aq,"waiting_cpus"): aq.waiting_cpus = 0
                            if not hasattr(aq,"waiting_jobs"): aq.waiting_jobs = []
                            queue_to_assign = aq
                else: print(f"ENV.ASSIGN_WAITING_JOBS: parsing of hard_queue_list failed. Blocks:{blocks}")

                # Find number of requested processors
                res3   = run_command(f"qstat -j {jp} | grep 'parallel environment'")
                if not res3.ok: raise RuntimeError(f"ENV.ASSIGN_WAITING_JOBS: {res3.command} failed:\n{res3.stderr}")
                text3  = dec3.stdout.rstrip().splitlines()[0]
                blocks = text3.split()
                if len(blocks) == 5 and blocks[4].isdigit():
                    queue_to_assign.waiting_cpus += int(blocks[4])
                    queue_to_assign.waiting_jobs.append(jp)
                    self.jobs_assigned.append(jp) 
                    self.jobs_pending.remove(jp) 
                    if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: job: {jp} assigned to {aq.name}")
                    if debug > 0: print(f"ENV.ASSIGN_WAITING_JOBS: queue has now {queue_to_assign.waiting_cpus} cpus waiting")
                else: print(f"ENV.ASSIGN_WAITING_JOBS: parsing of requested processors failed. Blocks:{blocks}")

            elif self.scheduler == "slurm": 
                pass

            ### Flushes out old assigned job ids, so that one of the checks above, doesnt get too costly
            if len(self.jobs_assigned) > 0:
                min_job_id = np.min(all_job_id)
                for ja in self.jobs_assigned[:]:
                    if ja < (min_job_id + 5000): self.jobs_assigned.remove(ja)

    ######
    def get_user_running(self, method: str='direct', debug: int=0):
        if not hasattr(self,"commands"): self.set_commands()
        self.user_running_cpus = 0
        self.user_running_jobs = 0
        if len(self.available_queues) == 0: 
            print("ENV.CHECK_USER_RUNNING: please set available queues first by running the method 'set_queues'") 
            return None

        ## Method 1 - Queue by Queue
        if method == 'queues': 
            for idx, q in enumerate(self.available_queues):
                cpus, jobs     = q.get_user_running(debug=debug)
                self.user_running_cpus += cpus
                self.user_running_jobs += jobs

        ## Method 2 - Directly
        elif method == 'direct':
            res = run_command(self.commands["get_user_usage"])
            if not res.ok: raise RuntimeError(f"ENV.CHECK_USER_RUNNING: {res.command} failed:\n{res.stderr}")
            text = res.stdout.rstrip().splitlines()

            ## SGE clusters
            if self.scheduler == "sge":
                try:
                    for line in text:           
                        blocks = line.split()
                        if len(blocks) == 9:
                            if blocks[4] == 'r':
                                self.user_running_cpus  += int(blocks[8])
                                self.user_running_jobs  += 1
                except Exception as exc:
                    self.user_running_cpus += int(0)
                    self.user_running_jobs += int(0)
                    print("ENV.CHECK_USER_RUNNING: exception:", exc)
        
            ## SLURM clusters
            elif self.scheduler == "slurm":
                try:
                    for line in text:
                        blocks = line.split()
                        if len(blocks) == 9:
                            if blocks[3] == self.user and blocks[4] == 'R':
                                self.user_running_cpus      += int(blocks[6])
                                self.user_running_jobs      += 1
                except Exception as exc:
                    self.user_running_cpus = int(0)
                    self.user_running_jobs = int(0)
                    print("ENV.CHECK_USER_RUNNING: exception:", exc)
        return self.user_running_cpus, self.user_running_jobs
         
    ######
    def get_best_queue(self, autoselect: bool=False, debug: int=0):
        """
        Selects the best queue for submission.

        Parameters:
            autoselect (bool):           Whether to auto-select all available queues.
            debug (int):                 Verbosity level.

        Returns:
            object | None: Selected queue object, or `None`.
        """
   
        ## If user has not selected queues yet. Then we take all available queues
        if len(self.selected_queues) == 0: 
            print(f"GET_BEST_QUEUE: queues have not been selected. Taking all available queues")
            target_queues = getattr(self,"available_queues")
            if autoselect:
                for aq in self.available_queues:
                    aq.select_queue()
        elif len(self.available_queues) > 0:
            target_queues = getattr(self,"selected_queues")
        else:
            print(f"GET_BEST_QUEUE: neither selected nor available queues were found")
            return None

        # Assign Waiting Jobs. Point (2) in intro
        self.assign_waiting_jobs()

        # Retrieve score. Point (1) in intro
        scores = []
        for idx, q in enumerate(target_queues):
            tmp = q.get_queue_score(method=self.method)
            scores.append(tmp)
            if debug > 0: print(f"GET_BEST_QUEUE: evaluated {q.name} with score {tmp:8.4f}")

        # Select best
        best_idx = np.argmax(scores) 
        if debug > 0: print(f"GET_BEST_QUEUE: selected best_idx={best_idx} of {scores}")
        target_queues[best_idx].update_settings(debug=max(debug-1,0))
        if debug > 0: print(f"GET_BEST_QUEUE: returning {target_queues[best_idx].name}")
        return target_queues[best_idx]

    ######
    def check_submitted(self, job_name: str, debug: int=0):
        if not hasattr(self,"commands"):   self.set_commands()
        if self.scheduler == "local": return False 

        res = run_command(self.commands["check_job"])
        #if not res.ok: raise RuntimeError(f"ENV.CHECK_SUBMITTED: {res.command} failed:\n{res.stderr}")

        flat = res.stdout.replace("\n", "")
        if self.scheduler == "sge": flat = flat.replace("<","").replace(">","").replace("/","").replace("JB_name","").split()
        if str(job_name) in flat: found = True
        else:                     found = False
        return found

#########################
###  User Interaction ###
#########################
    def set_queues(self, debug: int=0):
        if not hasattr(self,"scheduler"):  self.set_scheduler()

        ## If it is not a computation cluster, returns an empty list
        if self.scheduler == "local": 
            print("\tENV.SET_QUEUES: Identified local computer, returning empty list of available queues")
            return self.available_queues

        if self.scheduler in ['slurm','sge']: self.read_job_array_max_size(debug=debug)
        if not hasattr(self,"mqueues"):       self.get_mqueues()

        suggested_names = list(q.name for q in self.mqueues if q.available)
        print("\t-------------------------------------------------------------------------------------")
        print(f"\tSetting Queues For Environment")
        print("\t-------------------------------------------------------------------------------------")

        if len(suggested_names) > 0: 
            print(f"\tThe following Queues were found:")
            for n in suggested_names:
                print(f"\t{n}")
            message = "\tDo you want to keep ALL suggested Queues? Y/N "
            print(" ")
            keep = read_user_input(message=message, rtext_options=["Y", "N", "y", "n"]) 

            if keep == "Y" or keep == 'y':        
                user_q = list(q.name for q in self.mqueues) 
                verify  = False
                correct = True
            elif keep == "N" or keep == 'n':      
                verify = True
                user_q = []
                message = "\tWrite the Queues/Partitions that will be available to SCOPE. Write them one by one: Enter to Stop  "
                finished = False
                while not finished: 
                    tmp = read_user_input(message=message, rtype_options=[str]) 
                    if tmp != '':    
                        interpreted_q = tmp.strip().replace(",","").split(" ")
                        for iq in interpreted_q:
                            if iq != '': user_q.append(iq.strip())
                    else: finished = True
            else: correct = False
                    
        elif len(suggested_names) == 0: 
            verify = True
            user_q = []
            message = "\tWrite the Queues/Partitions that will be available to SCOPE. Write them one by one: Enter to Stop  "
            finished = False
            while not finished: 
                tmp = read_user_input(message=message, rtype_options=[str]) 
                if tmp != '':    
                    interpreted_q = tmp.strip().replace(",","").split(" ")
                    for iq in interpreted_q:
                        if iq != '': user_q.append(iq.strip())
                else: finished = True
                            
        if len(user_q) > 0 and verify:
            print(f" ")
            print(f"\tThe Interpreted Queues are:") #{','.join(user_q)}")
            for q in user_q:
                print(f"\t{q}")
            
            message = f"\tIs that correct? Y/N "
            tmp = read_user_input(message=message, rtext_options=["Y", "N", "y", "n"]) 

            if tmp == "Y" or tmp == 'y':      correct = True
            elif tmp == "N" or tmp == 'n':    correct = False
            else:                             correct = False

        if correct:
            allowed = slurm_user_partitions(self) if self.scheduler == "slurm" else None
            for uq in user_q:
                ## The queue with that exact name, else the one with that alias; a similar name only when neither exists.
                ## Accepting a similar name never renames the queue's alias (it would later match the typed name too).
                chosen = match_queue(self.mqueues, uq)
                if chosen is None:
                    for mq in self.mqueues:
                        if (uq in mq.name or mq.name in uq):
                            message = f"\tI found a similar queue as the one you requested. Is {mq.name} your selection: {uq}? Y/N "
                            tmp = read_user_input(message=message, rtext_options=["Y", "N", "y", "n"])
                            if tmp == "Y" or tmp == 'y': chosen = mq; break
                if chosen is None: print(f"SET_QUEUES: could not find {uq} in the system queues"); continue
                if allowed is not None and chosen.name not in allowed:
                    print(f"SET_QUEUES: skipping {chosen.name}: your Slurm account cannot submit to it (sacctmgr lists: {', '.join(sorted(allowed))})")
                    continue
                if chosen.name not in list(aq.name for aq in self.available_queues):
                    chosen.set_nodes()
                    self.available_queues.append(chosen)
        else:
            print(f"SET_QUEUES: You said the interpreted queues are not correct. Please restart function to repeat the process")
            return self.available_queues

        ####################
        ## Queue Priority ##
        ####################
        if correct and len(self.available_queues) > 0:
            print("")
            print(f"\t---------------------------------------------------------------------------------------- ")
            print(f"\t Setting Queue Priorities")
            print(f"\t---------------------------------------------------------------------------------------- ")
            print(f"\tDo you want to set manual priorities for the queues?                                      ")
            print(f"\tYES: the value you introduce will weight the ratio of free-CPU/total-CPU among queues")
            print(f"\t     so Occupancy will still determine the best queue")
            print(f"\tNO:  all queues will be valued equally, and will be chosen based on the above ratio ")
            print(" ")

            message = "\tY/N "
            prio = read_user_input(message=message, rtext_options=["Y", "N", "y", "n"]) 

            if prio == "Y" or prio == "y":
                print("\tSetting Priorities. Please type integer or float")
                for q in self.available_queues:
                    message = f"\tSet priority for queue={q.name}: "
                    q_prio = read_user_input(message=message, rtype_options=[int, float], debug=0) 
                    q.set_priority(prio=q_prio)
            elif prio == "N" or prio == "n":
                for q in self.available_queues:
                    q.set_priority(prio=int(1))
            return self.available_queues

    def set_fallback_time_limit(self, debug: int=0):
        """Asks for the wall time (minutes) to request on a Slurm partition with MaxTime=UNLIMITED and no DefaultTime,
        when the input sets no time_limit (&environment). Enter keeps none: such jobs then ask for 30 days."""
        if getattr(self, "scheduler", "local") != "slurm" or not interactive(): return getattr(self, "fallback_time_limit", None)   ## no terminal: keep what is set
        unlimited = [q.name for q in getattr(self, "available_queues", []) if getattr(q, "time_limit", None) is None and getattr(q, "default_time_limit", None) is None]
        print("")
        print(f"\t---------------------------------------------------------------------------------------- ")
        print(f"\t Fallback Wall Time")
        print(f"\t---------------------------------------------------------------------------------------- ")
        if unlimited: print(f"\tThese queues have no maximum and no default wall time: {', '.join(unlimited)}.")
        print(f"\tWall time in minutes requested on them when the input sets no time_limit (e.g. 1440). Without one, jobs ask for 30 days.")
        value = read_user_input(message="\tMinutes, or Enter for none: ", rtype_options=[int], validator=lambda v: v > 0, default="none")
        self.fallback_time_limit = None if value == "none" else int(value)
        return self.fallback_time_limit

###############
###  Paths  ###
###############
    def set_storage_path(self, debug: int=0):
        # Configure readline to use tab completion
        configure_path_completion()
        self.storage_path = os.path.abspath(str(input("\tPlease specify path of storage folder (with autocomplete): ")))
        if not self.storage_path.endswith("/"):
            self.storage_path += "/"
        return self.storage_path

    def set_scope_program(self, debug: int=0):
        configure_path_completion()
        self.scope_program = os.path.abspath(str(input("\tPlease Specify Main scope Folder (with autocomplete):")))
        if self.scope_program[-1] != '/': self.scope_program += '/'
        return self.scope_program

    def set_paths(self, create_folders: bool=True, debug: int=0):
        print("\t--------------------------------------------------------------------------------------------------------------")
        print("\t Setting Paths")
        print("\t--------------------------------------------------------------------------------------------------------------")
        print("\tSCOPE connects a list of sources (molecules/cells), with their computations, and data")
        print("\tThe data is stored in system files. Please define the GENERAL paths where these 3 elements will be stored.")
        print("\t")
        print("\t                          SOURCE <--> COMPUTATION <--> SYSTEM")
        print("\t")
        print("\tNotice that each SYSTEM will have its own subfolder inside those paths.")
        print("\tAlong the process, you can use autocomplete, and a default is shown in brackets if available [default].")
        print("\t--------------------------------------------------------------------------------------------------------------")

        ## Loads Defaults:
        config_dict = load_config()
        default_sources_path      = str(config_dict.get("last_sources_path",""))
        default_systems_path      = str(config_dict.get("last_systems_path",""))
        default_computations_path = str(config_dict.get("last_computations_path",""))
        if debug > 0: 
            print("ENV.SET_PATHS: default read for sources:", default_sources_path)
            print("ENV.SET_PATHS: default read for systems:", default_systems_path)
            print("ENV.SET_PATHS: default read for computations:", default_computations_path)

        ## Reads user choices with autocomplete and defaults
        configure_path_completion()
        message1 = "\tPlease Specify SOURCES Path (with autocomplete): "
        message2 = "\tPlease Specify SYSTEMS Path (with autocomplete): "
        message3 = "\tPlease Specify COMPUTATIONS Path (with autocomplete): "
        self.sources_path       = os.path.abspath(input_with_default(message1, default_sources_path))
        self.systems_path       = os.path.abspath(input_with_default(message2, default_systems_path))
        self.computations_path  = os.path.abspath(input_with_default(message3, default_computations_path))
        if self.sources_path[-1]       != '/': self.sources_path      += '/'
        if self.systems_path[-1]       != '/': self.systems_path      += '/'
        if self.computations_path[-1]  != '/': self.computations_path += '/'

        ## Defines which data must be stored and saves it
        data = {
            "last_sources_path": self.sources_path,
            "last_systems_path": self.systems_path,
            "last_computations_path": self.computations_path}
        save_to_config(data)

        ## Create Folders if necessary:
        if create_folders and debug > 0: print("\tFolders will be created if necessary")
        if not os.path.isdir(self.sources_path)      and create_folders: os.makedirs(self.sources_path, exist_ok=True)
        if not os.path.isdir(self.systems_path)      and create_folders: os.makedirs(self.systems_path, exist_ok=True)
        if not os.path.isdir(self.computations_path) and create_folders: os.makedirs(self.computations_path, exist_ok=True)

        ## Not implemented yet
        #print("\t--------------------------------------------------------------------------------------------------------------")
        #print("\tAdditionally, you can specify: (1) a storage (scratch or data) folder --> Run environment.set_storage_path()")
        #print("\t                               (2) the folder where the program is    --> Run environment.set_scope_program()")
        #print("\t--------------------------------------------------------------------------------------------------------------")
        print("")

    def check_paths(self, debug: int=0):
        if not hasattr(self,"sources_path"):  self.set_paths()
        self.issources_path       = os.path.isdir(self.sources_path)
        self.issystems_path       = os.path.isdir(self.systems_path)
        self.iscomputations_path  = os.path.isdir(self.computations_path)
        if not os.path.isdir(self.sources_path):      print(f"ENVIRONMENT.CHECK_PATHS: {self.sources_path} does not exist")
        if not os.path.isdir(self.systems_path):      print(f"ENVIRONMENT.CHECK_PATHS: {self.systems_path} does not exist")
        if not os.path.isdir(self.computations_path): print(f"ENVIRONMENT.CHECK_PATHS: {self.computations_path} does not exist")
        if self.issystems_path and self.iscomputations_path and self.issources_path:  return True
        else:                                                                         return False

###############
### Project ###
###############
    def get_all_systems(self):
        from scope.read_write import load_binary
        systems = []
        print(f"ENV.GET_ALL_SYSTEMS: loading all systems from {self.systems_path}")
        for sys_folder in sorted(os.listdir(self.systems_path)):
            if os.path.isdir(f"{self.systems_path}{sys_folder}") and not sys_folder.startswith("."):
                for file in sorted(os.listdir(f"{self.systems_path}{sys_folder}")):
                    if file.endswith(".npy"):
                        file_path = f"{self.systems_path}{sys_folder}/{file}" 
                        try:
                            sys = load_binary(file_path)
                            systems.append(sys)
                        except Exception as exc:
                            print(exc)
                            #pass
        return systems

################
### Software ###
################
    def set_software(self):
        if not hasattr(self,"scheduler"): self.set_scheduler() 
        if self.scheduler == "local": return None

        ## Loads Defaults:
        config_dict = load_config()
        default_g16 = str(config_dict.get("last_g16_module",""))
        default_qe  = str(config_dict.get("last_qe_module",""))

        print("\t-------------------------------------------------------------------------------------")
        print("\tSetting Software")
        print("\t-------------------------------------------------------------------------------------")
        print("\tSCOPE supports Gaussian16 and Quantum Espresso 7.0")
        print("\tIt also expects to use preinstalled modules in the system")
        print("\t------")
        print("\tYou will be now asked to introduce the modules that should be called for these two codes")
        print("\tAlternatively, modify the functions below to your liking")
        print("\t - G16: gen_G16_subfile in scope/software/gaussian.g16_input ")
        print("\t - QE:  gen_QE_subfile  in scope/software/quantum_espresso.qe_input ")
        print("\tIndeed, it is recommended to check and adapt those functions, if needed")
        print("\t------")
        print("")
        message = "\tPlease, introduce the module to run GAUSSIAN16 in this cluster (Skip if G16 is not available): "
        self.g16_module = str(input_with_default(message, default_g16))
        message = "\tNow introduce the module to run QUANTUM ESPRESSO 7.0 in this cluster (Skip if QE is not available): "
        self.qe_module = str(input_with_default(message, default_qe))
        print("")

        ## Stores modules data in config_file, for future defaults
        data = {"last_g16_module": self.g16_module, "last_qe_module": self.qe_module}
        save_to_config(data)

    def check_software(self, debug: int=0) -> dict:
        """Runs software-specific static checks for each configured non-empty module.

        Parameters:
            debug: 1 prints summaries and warnings; higher values expose nested
                software checks and shell diagnostics.

        Returns:
            Reports keyed by software, also stored in self.software_checks.
            'available' means an executable was found, not that it runs correctly.

        Each module is loaded in an isolated Bash login shell. No allocations or
        calculations are started. Stores each preferred command in
        self.{software}_launcher, preserving an existing user/site choice.
        Set that attribute to None to select a fresh default after a module
        change. Runtime MPI validation is not implemented.
        """
        from scope.software.gaussian.g16_input import check_g16_launcher
        from scope.software.quantum_espresso.qe_input import check_qe_launcher

        self.software_checks = {}
        for software in ['g16', 'qe']:
            module = getattr(self, f"{software}_module", '')
            if not module or not module.strip(): continue

            if software == 'g16':
                report = check_g16_launcher(module, debug=max(debug - 1, 0))
            elif software == 'qe':
                report = check_qe_launcher(module, scheduler=getattr(self, 'scheduler', 'local'), debug=max(debug - 1, 0))
            launcher_attribute = f'{software}_launcher'
            launcher = getattr(self, launcher_attribute, None) or report['launcher']
            setattr(self, launcher_attribute, launcher)
            report['launcher'] = launcher
            if software == 'qe' and launcher and launcher not in report['launcher_candidates']: report['warnings'].append('Configured launcher not detected; retained as a site override.')
            self.software_checks[software] = report

            if debug > 0:
                print(f'\tChecking Software: {software.upper()}:')
                executable = report['checks'].get('executable')
                if executable is not None and executable.ok: 
                    print(f'\t    Executable: {executable.stdout}')
                if report.get('mpi_family'): 
                    print(f'\t    MPI: {report["mpi_family"]} (inferred)')
                print(f'\t    Launcher: {launcher or "not selected"}')
                if 'launcher_candidates' in report: print(f'\t    Candidates: {", ".join(report["launcher_candidates"]) or "none"}')
                for warning in report['warnings']: print(f'\t    Warning: {warning}')
                print('')

        return self.software_checks

########################
###  Dunder Methods  ###
########################
    def __repr__(self) -> None:
        to_print  = f'\n'
        to_print += f'\t-------------------------------------------------------\n'
        to_print += f'\t                  SCOPE Environment \n'
        to_print += f'\t-------------------------------------------------------\n'
        to_print += f'\tUser                  = {self.user}\n'
        to_print += f'\tGroup                 = {self.group}\n'
        to_print += f'\n'
        if hasattr(self,"sources_path"):  
            to_print += f'\tPaths:\n'
            to_print += f'\t\tSources             = {self.sources_path}\n'
            to_print += f'\t\tSystems             = {self.systems_path}\n'
            to_print += f'\t\tComputations        = {self.computations_path}\n'
        if hasattr(self,"filepath"):   to_print += f'\t\tPath of save file   = {self.filepath}\n'
        if hasattr(self,"storage_path"):  to_print += f'\t\tStorage Path     = {self.storage_path}\n'
        if hasattr(self,"scope_program"): to_print += f'\t\tScope Program    = {self.scope_program}\n'
        to_print += f'\n'
        if hasattr(self,"qe_module") or hasattr(self,"g16_module"): 
            to_print += f'\tAvailable Software:\n'
        if hasattr(self,"g16_module"): to_print += f'\t\tModule of G16   = {self.g16_module}\n'
        if hasattr(self,"qe_module"):  to_print += f'\t\tModule of QE    = {self.qe_module}\n'
        to_print += f'\n'
        if hasattr(self,"available_queues"): 
            to_print += f'\tAvailable queues:\n'
            for idx, aq in enumerate(self.available_queues):
                to_print += f'\t\t{idx+1}: Name: {aq.name}, Time_limit: {aq.time_limit} minutes, #Nodes: {len(aq.nodes)}, Max_CPU_per_node: {aq.max_cpu_x_node}\n'
            to_print += f'\n'
        to_print += f'\tScheduler                = {self.scheduler}\n'
        if hasattr(self,"method"):     to_print += f'\tQueue Selection Method   = {self.method}\n'
        if getattr(self,"fallback_time_limit",None) is not None: to_print += f'\tFallback Wall Time (min) = {self.fallback_time_limit}\n'

        ## Prints the options added as local environment
        if hasattr(self,"added_attr"):
            if len(self.added_attr) > 0:  
                to_print += f'\n'
                to_print += f'\t---------------------------------------------------\n'
                to_print += f'\t LOCAL ENVIRONMENT OPTIONS ADDED:\n'
                to_print += f'\t---------------------------------------------------\n'
                string    = '\t{:15}| {:20}| {:10}\n'
                to_print += string.format('Key', 'Data Type', 'Value')
                for key in self.added_attr.keys():
                    val = self.added_attr[key]
                    to_print += f"{string.format(key, str(type(val)), str(val))}"
                to_print += f'\t---------------------------------------------------\n'
        return to_print

    def _add_attr(self, key: str, value):
        try:      attr = literal_eval(value)
        except:   attr = value
        if hasattr(self,"dct"): self.dct[key] = attr
        setattr(self, key, attr)

    def _mod_attr(self, key: str, value):           ## Same as above
        try:      attr = literal_eval(value)
        except:   attr = value
        if hasattr(self,"dct"): self.dct[key] = attr
        setattr(self, key, attr)

##############
## Commands ##
##############
@dataclass
class CommandResult: 
    """
    Stores the outcome of a shell command executed by SCOPE.

    Attributes:
        command (str):                  Command string that was executed.
        returncode (int):               Process return code.
        stdout (str):                   Captured standard output.
        stderr (str):                   Captured standard error.

    Methods:
        ok:                             Returns whether the command succeeded.
    """
    command: str
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

####
def run_command(cmd: str, timeout: int = 10) -> CommandResult:
    try:
        completed = subprocess.run(cmd,shell=True,capture_output=True,text=False,timeout=timeout)
        stdout = completed.stdout.decode('utf-8', errors='replace').strip()
        stderr = completed.stderr.decode('utf-8', errors='replace').strip()
        return CommandResult(command=cmd,returncode=completed.returncode,stdout=stdout,stderr=stderr)
    except subprocess.TimeoutExpired:
        return CommandResult(cmd, -2, "", "Command timed out")
    except FileNotFoundError as e:
        return CommandResult(cmd, -1, "", str(e))

####
def match_queue(queues: list, name: str):
    """The queue of `queues` called `name`: the one with that exact name wins, else the first whose alias (alter_name) is `name`.
    None when neither exists. Exact names first, because an alias can repeat another queue's name (res_std with alias 'std')."""
    name = (name or "").strip()
    if not name: return None
    for q in queues:
        if q.name == name: return q
    for q in queues:
        if getattr(q, "alter_name", None) == name: return q
    return None

def interactive() -> bool:
    """True when someone can answer a question (stdin is a terminal); False in GUI or batch runs, where input() would fail."""
    import sys
    try: return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError): return False

def slurm_user_partitions(env: object=None) -> "set | None":
    """The Slurm partitions the user's account can submit to, from `sacctmgr show assoc`.
    None when that cannot be told: sacctmgr missing or failing, no association listed, or an association without a partition
    (which allows every partition). Then no queue is filtered out."""
    user = getattr(env, "user", None) or set_user()
    try:                                                       ## not run_command: its stripped output would hide an empty (= every partition) line
        done = subprocess.run(["sacctmgr", "-nP", "show", "assoc", f"user={user}", "format=partition"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired): return None
    if done.returncode != 0: return None
    lines = [l.strip() for l in done.stdout.splitlines()]
    if not lines or any(l == "" for l in lines): return None
    return set(lines)

#############
### OTHER ###
#############
def set_user():
    import getpass
    return getpass.getuser()

def set_group() -> str:
    if not hasattr(os, "getegid"):
        return ""
    try:
        import grp
        return grp.getgrgid(os.getegid()).gr_name
    except (ImportError, KeyError, OSError):
        return ""

def is_slurm_active():
    return run_command("scontrol show config").ok

def is_sge_active():
    return (run_command("qconf -sconf").ok and (run_command("qsub -dryrun /dev/null").ok or run_command("qsub -verify /dev/null").ok))

def write_test_job(scheduler: str):
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".sub") as f:
        if scheduler == "slurm":
            print("#!/bin/bash", file=f)
            print("#SBATCH -J test_job", file=f)
            print("#SBATCH -o test.out", file=f)
            print("#SBATCH -e test.err", file=f)
            print("#SBATCH --nodes=1", file=f)
            print("#SBATCH --ntasks=1", file=f)
            print("#SBATCH --time=00:01:00", file=f)
            print("echo test", file=f)
        elif scheduler == "sge":
            print("#!/bin/bash", file=f)
            print("#$ -N test_job", file=f)
            print("#$ -o test.out", file=f)
            print("#$ -e test.err", file=f)
            print("#$ -pe smp 1", file=f)
            print("#$ -l h_rt=00:01:00", file=f)
            print("echo test", file=f)
        return Path(f.name)

##############
### Checks ###
##############
def run_module_checks(module: str, commands: dict, timeout: int=10, debug: int=0) -> dict:
    """Loads a module in an isolated Bash login shell and collects static probes.

    Parameters:
        module: Module name(s), separated by spaces, as used by module load.
        commands: Named shell inspection commands; must not launch calculations.
        timeout: Maximum duration of the complete inspection, in seconds.
        debug: Verbosity; 1 reports shell failures.

    Returns:
        Named CommandResult objects, including 'module'. Probe stderr is merged
        into stdout. 'session' reports timeouts or incomplete shell execution.

    Module names are quoted, not interpreted as shell commands. Each software
    gets a fresh shell; its modules cannot alter the parent SCOPE environment.
    """
    import shlex
    from scope.classes_environment import CommandResult, run_command

    try: module_names = shlex.split(module)
    except ValueError as error: return {'module': CommandResult('module load', 1, '', str(error))}
    if not module_names: return {}
    commands = {'module': 'module load ' + shlex.join(module_names), **commands}
    marker   = '__SCOPE_SOFTWARE_CHECK__:'
    script   = f'''scope_check() {{
    printf '\\n{marker}%s\\n' "$1"
    shift
    eval "$1" 2>&1
    scope_check_status=$?
    printf '\\n{marker}status:%s\\n' "$scope_check_status"
    return "$scope_check_status"
}}
'''
    for name, command in commands.items():
        script += f'scope_check {shlex.quote(name)} {shlex.quote(command)}'
        script += ' || exit 1\n' if name == 'module' else '\n'
    result = run_command('bash -lc ' + shlex.quote(script), timeout=timeout)

    checks = {}
    name   = None
    output = []
    for line in result.stdout.splitlines():
        if line.startswith(marker + 'status:') and name is not None:
            checks[name] = CommandResult(commands[name], int(line.rsplit(':', 1)[1]), '\n'.join(output).strip(), '')
            name = None
        elif line.startswith(marker) and line[len(marker):] in commands:
            name   = line[len(marker):]
            output = []
        elif name is not None: output.append(line)
    if result.returncode < 0 or not checks or name is not None: checks['session'] = result
    if debug > 0 and 'session' in checks: print(f'CHECK_SOFTWARE: Shell inspection incomplete: {result.stderr or result.stdout}')
    return checks
