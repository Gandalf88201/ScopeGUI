"""Alternative task runner with separate execution, recovery and continuation construction.

Use run_task_v2() explicitly; CLI execution is unchanged. Shared preflight checks
and native SCOPE registration/submission methods are reused. All continuation
selection and construction below is independent of Job's continuation setter.

Under Testing
"""
import os

import numpy as np
from scope.classes_input import interpret_workflow_from_user, set_input_data
from scope.read_write import load_binary
from scope.run_task import verify_files, verify_paths, verify_status, _one_line
from scope.classes_workflow import SubmissionError
from scope.submission import get_active_jobs, submit_job_array

def _refused(comp: object, exc: SubmissionError) -> str:
    """The report line of a submission the scheduler refused (the other computations go on)."""
    reason = _one_line(exc.reason)
    print(f"RUN_TASK_V2: submission failed for {comp.out_path}: {reason}")
    return f"Submission failed for {comp.out_path} --> {reason}\n"

########
def run_task_v2(sys_path: str, inp_paths: list, global_env: str | object, handle_errors: bool=False, debug: int=0) -> str:
    """Processes tasks for a given System

    Parameters:
        sys_path (str): Path of a stored System file.
        inp_paths (list): SCOPE task files, processed in order.
        global_env (str | object): Environment file or loaded Environment.
        handle_errors (bool): Archives failed outputs and allow same-run retries.
        debug (int): At 1, prints a numbered trace and a final summary.
            Higher levels include details from the parsers and queue checks.

    Returns:
        str: Unresolved failures or exhausted recovery strategies.

    New Computations might be created, and are processed during the same invocation.
    """
    if debug > 0: print('##################\n- Starting SCOPE -\n##################\n')

    # 0) Checks the files and branch markers before loading the System.
    if not verify_files(sys_path, global_env, inp_paths, debug=debug): raise ValueError('RUN_TASK: File verification failed')
    # verify_status() lists the supplied parent directory when printing its trace.
    status_debug = debug if os.path.dirname(sys_path) else 0
    if not verify_status(sys_path, inp_paths, debug=status_debug):
        if debug > 0:
            print(f'RUN_TASK, step 0.2: Skipping {sys_path}.')
            system_name = os.path.splitext(os.path.basename(sys_path))[0]
            print_run_recap(system_name, len(inp_paths), set(), '', skip_reason='No requested branch is active.')
        return ''

    # Loads System
    system = load_binary(sys_path)
    if debug > 0: print(f'RUN_TASK, step 0.3: Loaded System {system.name} from {sys_path}')

    # Loads Environment
    if isinstance(global_env,str):
        if debug > 0: print(f'RUN_TASK, step 0.4: Loading Environment from {global_env}')
        global_env = load_binary(global_env)
    if not verify_paths(global_env, system, debug=debug): raise ValueError('RUN_TASK: Path verification failed')
    report = ''
    saved_to = None
    unavailable_branches = set()
    jobs_seen = set()
    jobs_evaluated = set()

    for task_number, inp_path in enumerate(inp_paths,1):
        if debug > 0:
            print(f'\n#####################\n- Starting JOB {task_number}/{len(inp_paths)} -\n#####################')
            print(f'RUN_TASK, step 1.1: Task file: {inp_path}')
        _, options, job_data, qc_data = set_input_data(inp_path, debug=max(debug-1,0))
        
        # 1) Reads the task settings and selects the branch and workflows.
        global_env.read_job_specs(inp_path, debug=max(debug-1,0))
        if global_env.scheduler == 'local':
            if debug > 0: print('RUN_TASK, step 1.3: Local environment. Submission disabled.')
            options._mod_attr('want_submit',False)
            options._mod_attr('overwrite_inputs',False)
            options._mod_attr('overwrite_logs',False)

        exists, branch = system.find_branch(job_data.branch)
        if not exists:
            if debug > 0: print(f'RUN_TASK, step 1.4: Creating branch {job_data.branch!r}')
            branch = system.add_branch(job_data.branch)
        if not os.path.isdir(branch.path):
            if branch.name not in unavailable_branches:
                message = (
                    f"Skipped {system.name}/{branch.name}: branch folder not found: {branch.path}\n"
                    "Check whether it was moved or renamed; restore the folder to resume.\n"
                    "To restart this branch, run in Python:\n"
                    "    from scope.read_write import load_binary\n"
                    f"    system = load_binary({sys_path!r})\n"
                    f"    system.remove_branch({branch.name!r})\n"
                    "    system.save()\n"
                    "Then relaunch the SCOPE tasks.\n"
                )
                if debug > 0: print('RUN_TASK, step 1.4: Branch folder missing.')
                print(message,end='')
                report += message
                unavailable_branches.add(branch.name)
            continue

        if debug > 0: print(f'RUN_TASK, step 1.5: Workflow selection: {job_data.workflow!r}')
        for name in interpret_workflow_from_user(system, job_data, debug=debug):
            if debug > 0: print(f'\nRUN_TASK, step 2.0: Workflow {name!r} in branch {branch.name!r}')
            exists, workflow = branch.find_workflow(name)
            if not exists:
                workflow = branch.add_workflow(name)
                system.should_save = True
            if workflow is None: 
                raise ValueError(f'RUN_TASK: Could not create workflow for source {name!r}')

            # 2) Resolves the Job and checks its requisites before setup.
            if debug > 0: print(f'RUN_TASK, step 2.1: Job {job_data.job!r}')
            exists, job = workflow.find_job(job_data=job_data)
            if not exists:
                if debug > 0: print('RUN_TASK, step 2.2: Creating Job from task settings.')
                job = workflow.add_job(job_data)
                system.should_save = True
            else:
                if debug > 0: print('RUN_TASK, step 2.2: Checking stored Job settings.')
                job.check_job_data(inp_path=inp_path, debug=debug)
            if debug > 0: jobs_seen.add(job)
            if not job.check_requisites(debug=max(debug-1,0)):
                if debug > 0:
                    if not job.requisites_fulfilled: print(f'RUN_TASK, step 2.3: Waiting for required Jobs: {job.requisites}')
                    if not job.constrains_fulfilled: print(f'RUN_TASK, step 2.3: Skipped by Job constraints: {job.constrains}')
                continue
            if debug > 0:
                print('RUN_TASK, step 2.3: Requisites passed.')
                print(f'RUN_TASK, step 2.4: Setting up computations (job_setup={job.job_setup!r}).')
                job_number = workflow.jobs.index(job)+1

            array_computations = None
            if job.job_setup == 'findiff' and options.want_submit:
                if global_env.scheduler not in ['slurm','sge']:
                    report += f'{job.path} --> Submitting a findiff Job with run_task_v2 requires Slurm or SGE.\n'
                    continue
                try:
                    active_jobs = get_active_jobs(global_env)
                except RuntimeError as exc:
                    report += f'{job.path} --> {exc}\n'
                    continue
                jobdir = os.path.realpath(job.path)
                active_ids = {job_id for job_id, (_,_,path) in active_jobs.items() if path is None or os.path.realpath(path) == jobdir}
                # Recognizes individual submissions made before this Job used arrays.
                active_names = {active_jobs[job_id][1] for job_id in active_ids if job_id.isdigit()}
                array_computations = []
                skipped_active = 0

            # 3) Processes each Computation, including continuations appended during this invocation.
            report += job.set_computations_from_setup(qc_data, debug=debug) or ''
            if debug > 0 and not job.computations: print('    No computations to process for this Job.')
            for comp_number, comp in enumerate(job.computations,1):
                if debug > 0:
                    keyword = f' -> Keyword: {comp.keyword!r}' if comp.keyword else ''
                    print_inside_heading(f' {system.name} -> {branch.name} -> {workflow.name} -> {job.name} -> Step: {comp.step} -> Run: {comp.run_number}{keyword}')
                    print(f'RUN_TASK, step 3.0: Job {job_number}/{len(workflow.jobs)}, computation {comp_number}/{len(job.computations)}')
                if array_computations is not None and not options.ignore_submitted:
                    if str(getattr(comp,'job_id',None)) in active_ids or comp.name in active_names:
                        skipped_active += 1
                        if debug > 0: print('    Already queued or running. Waiting for output.')
                        continue
                message = process_computation(comp, inp_path, global_env, options, handle_errors=handle_errors, array_computations=array_computations, debug=debug)
                if debug > 0 and message: print(f'    {message.rstrip()}')
                report += message

            job.register(debug=max(debug-1,0))
            workflow.register(debug=max(debug-1,0))
            if debug > 0: jobs_evaluated.add(job)

            # 5.4) Submits the collected finite-difference Computations.
            if debug > 0 and array_computations is not None:
                print_findiff_summary(job, len(array_computations), skipped_active)
            if array_computations:
                message = submit_findiff_arrays(job, array_computations, global_env, options, active_jobs, debug=debug)
                if debug > 0 and message: print(f'    {message.rstrip()}')
                report += message

        # 6) Updates branch status and saves pending changes.
        branch.register(debug=max(debug-1,0))
        if getattr(system,'should_save',False):
            system.save()
            saved_to = None if system.should_save else system.system_file
    if debug > 0:
        print_run_recap(system.name, len(inp_paths), jobs_evaluated, report, skipped_jobs=len(jobs_seen-jobs_evaluated), saved_to=saved_to)
    return report

#####################
# Report formatting #
#####################
def print_inside_heading(heading: str) -> None:
    """Prints a heading between horizontal rules."""
    border = '-' * 74
    print(f'\n{border}\n{heading}\n{border}')

######
def print_run_recap(system_name: str, task_count: int, jobs: set, report: str, *, skipped_jobs: int=0, skip_reason: str='', saved_to: str | None=None) -> None:
    """Summarizes the Jobs evaluated during this invocation and includes the path of a successful task save."""
    print_inside_heading(f'RUN_TASK: Summary for {system_name}')
    print(f'    Task files supplied: {task_count}.')
    if skip_reason:
        print(f'    {skip_reason}')
        return

    finished   = sum(job.isfinished for job in jobs)
    successful = sum(job.isfinished and job.isgood for job in jobs)
    print(f'    Jobs evaluated: {len(jobs)}. Successful: {successful}. Unfinished: {len(jobs)-finished}.')
    if finished > successful: print(f'    Jobs finished without passing their checks: {finished-successful}.')
    if skipped_jobs: print(f'    Jobs skipped before setup: {skipped_jobs}.')
    if report: print('    See the returned report for items that need attention.')
    else:      print('    No follow-up messages in the report.')
    if saved_to: print(f'    Saved to {saved_to}')

######
def print_findiff_summary(job: object, ready: int, skipped_active: int) -> None:
    """Prints the Job and the number of Computations considered for array submission."""
    workflow = job._workflow
    branch   = workflow._branch
    print_inside_heading(f'RUN_TASK: Finite-differences Summary for {branch._system.name} -> {branch.name} -> {workflow.name} -> {job.name}')
    print(f'    Computations ready to submit: {ready}. Skipped (queued or running): {skipped_active}.')

######
def print_findiff_capacity(environment: object, active_jobs: int, active_cores: int, deferred: int) -> None:
    """Reports queue usage against the task limits and work deferred by those limits."""
    print(f'    Queue usage: {active_jobs}/{environment.max_jobs} job slots, {active_cores}/{environment.max_procs} cores.')
    print(f'    Each Computation requests {environment.requested_procs} cores.')
    if deferred: print(f'    Waiting for job or core capacity. Computations deferred: {deferred}.')

########
def submit_findiff_arrays(job: object, computations: list, environment: object, options: object, active_jobs: dict, debug: int=0) -> str:
    """Prepares and submits eligible finite-difference SCFs in job arrays.

    Limits each array by the task setting and the cluster's array limit.
    Counts the current queue elements against the task's job and CPU budgets.
    Assigns resources before preparing inputs. Saves the System after each
    accepted array with the element ID assigned to each Computation.

    Returns:
        str: Submission issue, or an empty string after submitting available work.
    """
    from tempfile import mkstemp
    from scope.software.quantum_espresso.qe_input import gen_qe_array_subfile

    array_size = environment.max_array_size
    if not hasattr(environment,'job_array_max_size'):
        environment.read_job_array_max_size(debug=max(debug-1,0))
    cluster_limit = environment.job_array_max_size
    if cluster_limit is not None: array_size = min(array_size,cluster_limit)
    if array_size == 0: return f'{job.path} --> Job arrays are disabled on this cluster.\n'

    procs = environment.requested_procs
    if procs < 1: return f'{job.path} --> A findiff array requires at least one core per Computation.\n'
    active_cores = sum(cores for cores,_,_ in active_jobs.values())
    available_jobs = environment.max_jobs - len(active_jobs)
    available_cores = environment.max_procs - active_cores
    count = int(min(len(computations),available_jobs,available_cores//procs))
    if debug > 0: print_findiff_capacity(environment, len(active_jobs), active_cores, len(computations)-max(count,0))
    if count <= 0: return ''

    system = job._workflow._branch._system
    job_name = f'{system.name}_{job.source.name}_{job.name}'
    id_separator = '.' if environment.scheduler == 'sge' else '_'
    for start in range(0,count,array_size):
        members = computations[start:min(start+array_size,count)]
        queue = environment.get_best_queue(debug=max(debug-1,0))
        if queue is None: return f'{job.path} --> No available partition for the findiff array.\n'
        for comp in members:
            comp.add_submission_init(nprocs=procs, queue=queue)
            comp.prepare_input(overwrite=options.overwrite_inputs, debug=debug)

        descriptor, sub_path = mkstemp(prefix=f'{job_name}.array-',suffix='.sub',dir=job.path)
        os.close(descriptor)
        task_ids = gen_qe_array_subfile(members, sub_path, job_name, queue, module=environment.qe_module, procs=procs, launcher=getattr(environment,'qe_launcher',None), debug=debug)
        try:
            array_id = submit_job_array(sub_path, environment)
        except RuntimeError as exc:
            return f'{job.path} --> {exc}\n'
        for task_id, comp in zip(task_ids,members):
            comp.job_id = f'{array_id}{id_separator}{task_id}'
        system.should_save = True
        system.save()
        print(f'Submitted {environment.scheduler.upper()} array {array_id} for {job_name} ({len(members)} Computations)')
        if system.should_save:
            return f'{system.system_file} --> Could not save the Computation IDs for array {array_id}.\n'
    return ''


########
def process_computation(comp: object, inp_path: str, environment: object, options: object, handle_errors: bool=False, *, array_computations: list | None=None, debug: int=0) -> str:
    """Processes one Computation using the current task input and available files.

    Refreshes QC settings, checks for later runs, and locates input/output files.
    Missing output resets stored completion flags and triggers a submission
    check. With both files present, registers new results or reuses the existing
    registration, then evaluates continuations and failed-output handling.
    Output without its input is reported and left for inspection.

    Parameters:
        inp_path (str): Task file supplying the current QC settings.
        environment (object): Environment used for queue checks and submission.
        options (object): Submission and overwrite settings from the task.
        handle_errors (bool): Allows failed-output archiving and same-run retries.
        array_computations (list | None): Collects eligible attempts for a findiff array.

    Returns:
        str: Messages requiring attention, or '' when there is nothing to report.
    """
    system = comp._job._workflow._branch._system
    qc_refreshed = comp.check_qc_data(inp_path=inp_path, debug=max(debug-1,0))
    comp.check_updates(debug=max(debug-1,0))
    comp.check_files()
    if debug > 0:
        print(f'RUN_TASK, step 3.1: Output: {comp.out_path}')
        print(f'    Files: input={comp.input_exists}, output={comp.output_exists}, submission={comp.subfile_exists}')
        print(f"    is_update={getattr(comp,'is_update',False)}, has_update={comp.has_update}, QC settings refreshed={qc_refreshed}")

    # Deleted outputs invalidate cached results without erasing stored States.
    if not comp.output_exists:
        if debug > 0: print('RUN_TASK, step 3.2a: No output. Checking submission.')
        if comp.isregistered or getattr(comp,'isfinished',False) or getattr(comp,'isgood',False) or hasattr(comp,'output') or hasattr(comp,'output_lines'):
            comp.isregistered = False
            comp.isfinished   = False
            comp.isgood       = False
            comp.delete_lines()
            comp.delete_output()
            system.should_save = True
        return handle_pending_computation(comp, environment, options, array_computations=array_computations, debug=debug)
    if not comp.input_exists:
        if comp.has_update:
            if debug > 0: print('    Input missing for a superseded run. Keeping its output.')
            return ''
        return f'Missing input for current attempt: {comp.out_path} --> Inspect the computation files.\n'

    was_registered = comp.isregistered
    worked = True
    if not was_registered:
        if debug > 0: print('RUN_TASK, step 4: Registering output.')
        worked = comp.register(debug=max(debug-1,0))
        system.should_save = True
    if debug > 0 and worked:
        action = 'RUN_TASK, step 4: Using previously registered' if was_registered else '    Registered'
        result = 'last complete optimization geometry' if comp.status == 'no_scf_convergence' and comp.type in ['relax','vc-relax','opt','ts'] else 'results'
        print(f'{action} {result} on State {comp.qc_data.fstate!r} (status={comp.status}).')
    return handle_continuation(comp, environment, options, registration_worked=worked, handle_errors=handle_errors, array_computations=array_computations, debug=debug)


def handle_pending_computation(comp: object, environment: object, options: object, *, array_computations: list | None=None, debug: int=0) -> str:
    """Checks whether a Computation can be submitted.

    Queues the attempt for an array when collecting finite differences.
    Other submissions use comp.run() for resource selection and submission.
    Skips when submission is disabled or a later run exists. 
    Preceding steps with the same keyword must have their
    input/output files and be registered and finished. 
    A queued/running attempt waits unless options.ignore_submitted=True. 

    Returns:
        str: A report message, which can be '' if no issues are found. 
    """
    if comp.has_update:
        if debug > 0: print('    Output missing for a superseded run. Skipping submission.')
        return ''
    if not options.want_submit:
        if debug > 0: print('    Output pending. Submission is disabled.')
        return ''

    # Later steps wait for preceding steps with the same keyword to finish and register.
    if comp.step > 1:
        previous_steps = {}
        for previous in comp._job.computations:
            if previous.keyword == comp.keyword and previous.step < comp.step:
                latest = previous_steps.get(previous.step)
                if latest is None or previous.run_number > latest.run_number: previous_steps[previous.step] = previous
        waiting_step = None if comp.step-1 in previous_steps else comp.step-1
        for previous in previous_steps.values():
            previous.check_files()
            if not previous.input_exists or not previous.output_exists or not previous.isregistered or not getattr(previous,'isfinished',False) or previous.has_update:
                waiting_step = previous.step if waiting_step is None else min(waiting_step,previous.step)
        if waiting_step is not None:
            if debug > 0: print(f'    Waiting for step {waiting_step} to finish and register.')
            return ''

    # In general, check whether the current attempt is queued or running before submission.
    if array_computations is None:
        comp.check_submission_status(environment, debug=max(debug-1,0))
        if comp.isrunning and not options.ignore_submitted:
            if debug > 0: print('    Already queued or running. Waiting for output.')
            return ''

    # The Computation requires an initial State (istate) with geometry.
    if not comp.verify_state(comp.qc_data.istate): 
        return f"Retry pending for {comp.out_path} --> Initial state '{comp.qc_data.istate}' is missing or lacks geometry.\n"

    # Submit the current attempt, which creates input files and queues the job.
    if array_computations is not None:
        if debug > 0: print(f'    Adding {comp.inp_name} to the findiff submission list.')
        array_computations.append(comp)
    else:
        if debug > 0: print(f'    Requesting submission from State {comp.qc_data.istate!r}.')
        # Marks the System for saving, even when submission fails, so that the new run number is recorded.
        try: comp.run(environment, options, debug=debug)
        except SubmissionError as exc:
            comp._job._workflow._branch._system.should_save = True
            return _refused(comp, exc)
        comp._job._workflow._branch._system.should_save = True
    return ''


def handle_continuation(comp: object, environment: object, options: object, registration_worked: bool, handle_errors: bool=False, *, array_computations: list | None=None, debug: int=0) -> str:
    """Evaluates recovery, optimization continuations and failed-output handling.

    Selects SCF recovery when comp.status is no_scf_convergence. Other recovery
    functions check whether they apply and supply their own reports.
    Creates or finds the recovery run before deciding whether to archive the
    failed output. If that run exists, keeps the previous run's output under
    its original filename. Aborted Computations create no new run; 
    their output may be archived before retrying the same run.

    Parameters:
        registration_worked (bool): Results were registered, or registration was
            already present. This does not mean comp.isgood=True.
        handle_errors (bool): Allows archiving and same-run retries after failed
            registration. SCF/optimization continuations can be created even
            when this is False.

    Returns:
        str: A report message, which can be '' if no issues are found. 
    """

    report = ''
    continuation_stopped = False

    # 1) SCF recovery
    if comp.status == 'no_scf_convergence':
        new_comp, message = recover_scf(comp, debug=debug)
        report += message
        continuation_stopped = new_comp is None
    # 2) Optimization recovery
    report += recover_optimization(comp, debug=debug)
    # 3) Repetitive optimization and minimum searches
    report += continue_rep_opt(comp, registration_worked, debug=debug)
    if registration_worked and comp._job.job_setup == 'find_minimum':
        if debug > 0: print('RUN_TASK, step 5.2: Checking minimum-search progress.')
        report += comp._job.continue_minimum_search(comp, debug=debug)
    # 4) Failed-output handling
    report += handle_failed_output(comp, environment, options, handle_errors=handle_errors, continuation_stopped=continuation_stopped, registration_worked=registration_worked, array_computations=array_computations, debug=debug)
    return report


def recover_scf(comp: object, debug: int=0) -> tuple[object | None,str]:
    """Creates or reuses an SCF retry for the supplied Computation.

    Expects the caller to have identified an SCF failure. Delegates QC settings,
    attempt limits, construction and reporting to set_continuation_computation().

    Returns:
        tuple[Computation | None, str]: Continuation Computation and report message
        Continuation is None when no further automatic SCF retry is available.
    """
    new_comp, message = set_continuation_computation(comp, 'scf', debug=debug)
    return new_comp, message

def handle_failed_output(comp: object, environment: object, options: object, handle_errors: bool=False, continuation_stopped: bool=False, registration_worked: bool=False, *, array_computations: list | None=None, debug: int=0) -> str:
    """Preserves, archives or retries an output whose registration failed.

    - This function is called as a last step when evaluation a potential continuation Computation. 
    - Preserves the file if a later run exists or recovery has stopped.
    - With error handling enabled, also preserves queued or running aborted
      attempts unless options.ignore_submitted=True.
    - Otherwise, it moves a nonempty output file to comp.out_path + '_part', or removes an
      empty output, and discards the stored lines and parser object.

    Aborted/empty attempts can be submitted again with the same step/run number
    when submission is enabled and the initial geometry exists. Other failures
    remain pending for a later invocation. No new Computation is created here.

    Parameters:
        handle_errors (bool): Permit file archiving/removal and automatic retry.
        continuation_stopped (bool): Recovery declined another attempt; retain
            the output for inspection.
        registration_worked (bool): Skips all file handling when True.
        array_computations (list | None): Collects same-run retries for a findiff array.

    Returns:
        str: A failure or pending-retry message, or '' if handled/preserved.
    """

    # Successful registration needs no failed-output handling.
    if debug > 0: print(f'RUN_TASK, step 5.3: Registration worked={registration_worked}')
    if registration_worked: return ''

    # Early exit when a later run exists or recovery has stopped.
    if comp.has_update:
        if debug > 0: print('    Keeping the superseded output.')
        comp.delete_lines()
        comp.delete_output()
        return ''
    if continuation_stopped: return ''

    # Deals with the current attempt's output when registration failed and no later run exists.
    if not handle_errors: return f'Registration failed for current attempt: {comp.out_path} --> Inspect the output or rerun with automatic error handling (-e).\n'

    # Preserves queued or running aborted attempts unless options.ignore_submitted=True.
    if comp.status == 'aborted' and options.want_submit and array_computations is None:
        comp.check_submission_status(environment, debug=max(debug-1,0))
        if comp.isrunning and not options.ignore_submitted:
            if debug > 0: print('    Already queued or running. Keeping the current output.')
            return ''

    # Removes empty output or archives nonempty output to comp.out_path + '_part'.
    comp.read_lines()
    empty_output = len(comp.output_lines) == 0
    if empty_output:
        if os.path.isfile(comp.out_path): os.remove(comp.out_path)
        if debug > 0: print('    Removed the empty output.')
    else: comp.store(debug=debug)
    # Deletes the stored lines and parser object, so that the next invocation will read the output file again.
    comp.delete_lines()
    comp.delete_output()
    comp.check_files()
    comp._job._workflow._branch._system.should_save = True

    # Attempts to submit the same run again (when submission is enabled) and the initial geometry exists.
    if comp.status == 'aborted' or empty_output:
        comp.isregistered = False
        comp.isfinished   = False
        comp.isgood       = False
        if options.want_submit and comp.verify_state(comp.qc_data.istate):
            if array_computations is not None:
                if debug > 0: print(f'    Adding {comp.inp_name} to the findiff submission list for a same-run retry.')
                array_computations.append(comp)
            else:
                if debug > 0: print(f'    Requesting the same run again from State {comp.qc_data.istate!r}.')
                try: comp.run(environment, options, debug=debug)
                except SubmissionError as exc: return _refused(comp, exc)
            return ''
        if options.want_submit: 
            return f"Retry pending for {comp.out_path} --> Initial state '{comp.qc_data.istate}' is missing or lacks geometry.\n"
        return f'Retry pending for {comp.out_path} --> Automatic submission is disabled.\n'
    return f'Retry pending for {comp.out_path} --> Run SCOPE again to prepare and submit the next attempt.\n'


def recover_optimization(comp: object, debug: int=0) -> str:
    """Selects recovery for an unsuccessful optimization or transition-state search.

    Acts only when job.must_be_good=True and the setup is not rep_opt.
    Leaves SCF failures to recover_scf() and aborted attempts to same-run retry.
    opt/relax/vc-relax reuse or create another run; 
    Creates/reuses Computations through set_continuation_computation(); files
    are left in place and no submission is made here.

    Returns:
        str: A run-count or failed-TS message, or '' when no report is needed.
    """

    # SCF failures are handled elsewhere
    if comp.status in ['no_scf_convergence','aborted']: 
        return ''

    # Rep_opt setups are handled elsewhere
    if comp.isgood or not comp._job.must_be_good or comp._job.job_setup == 'rep_opt': 
        return ''

    # Handles optimization-type jobs, including TS searches
    if comp.type in ['opt','relax','vc-relax']:
        _, message = set_continuation_computation(comp, 'opt', debug=debug)
        return message
    elif comp.type == 'ts':
        _, message = set_continuation_computation(comp, 'ts', debug=debug)
        return message
    return ''


def continue_rep_opt(comp: object, registration_worked: bool, debug: int=0) -> str:
    """Records a rep_opt attempt's energy and decides whether another step is needed.

    Does nothing for other Job setups beyond 'rep_opt'. 
    Stores available energy in job.energies in Hartree, even when this attempt cannot advance. 
    Only finished, registered attempts with no later run and status=worked/exhausted/stucked can advance.
    Job.check_convergence() checks the energy, forces and optimization status. 
    If not converged, creates the next step unless it exists or max_steps is reached. 
    Job.register() invoked later updates the overall Job status.

    Parameters:
        registration_worked (bool): Whether this attempt's registration worked
            or was already available; required before advancing.

    Returns:
        str: A step-limit message, or ''. Does not submit the next step.
    """

    job = comp._job

    # Early exit for other job_setups
    if job.job_setup != 'rep_opt': 
        return ''

    # Initializes energy convergence criterion, if it does not exist. 
    energy = getattr(comp,'energy',None)
    if energy is not None:
        if comp.step > len(job.energies): job.energies = np.pad(job.energies,(0,comp.step-len(job.energies)))
        job.energies[comp.step-1] = energy
    if not registration_worked or not comp.isfinished or comp.status not in ['worked','exhausted','stucked'] or comp.has_update: return ''
    if debug > 0: print('RUN_TASK, step 5.2: Checking repetitive optimization convergence.')
    if job.check_convergence(comp=comp, debug=debug):
        if debug > 0: print(f'    Repetitive optimization converged at step {comp.step}.')
        return ''
    exists, _ = job.find_computation(keyword=comp.keyword, step=comp.step+1, run_number=1)
    if comp.step < job.job_data.max_steps:
        if not exists:
            _, message = set_continuation_computation(comp, 'rep_opt', debug=debug)
            return message
        if debug > 0: print(f'    Continuing with existing optimization step {comp.step+1}.')
        return ''
    return f'Repetitive optimization exhausted {job.job_data.max_steps} steps without convergence: {comp.out_path} --> Check energy, forces and optimization status.\n'


def set_continuation_computation(comp: object, typ: str, debug: int=0) -> tuple[object | None,str]:
    """Reuses or constructs the Computation following the supplied attempt.

    Parameters:
        comp (object): Preceding Computation, already attached to its Job.
        typ (str): scf/opt/ts keep the step and advance run_number; rep_opt
            advances the step and starts run 1. All retain the keyword.

    Selects a recovery function for the software and requested recovery type.
    That function receives job_data.recovery (default 'standard') and chooses
    QC settings, starting State, attempt limits and report messages. Unsupported
    software/type combinations raise ValueError.

    Reuses existing continuations without re-evaluating their strategy and
    returns an empty message. Otherwise constructs the selected continuation
    and returns its strategy's message. Repetitive optimizations use the
    software's optimization strategy for each new step.

    A new run marks the preceding run has_update=True; a rep_opt step does not.
    New Computations receive origin='<software>_<typ>_recovery_<strategy>'.
    Each strategy has its own attempt count; returning to a previous strategy
    resumes its count. Older origins without a strategy suffix do not count.
    Existing Computations retain their origin when reused or resubmitted.
    New Computations mark Job/Workflow status for registration and the System
    for saving. Input/output files are not generated or moved here, and no job
    is submitted. The Job continuation method is not called.

    Returns:
        tuple[Computation | None,str]: Existing/new successor and an optional
            report message. None indicates that the recovery strategy or
            rep_opt step limit permits no further attempt.
    """
    if typ not in ['scf','opt','ts','rep_opt']: raise ValueError(f'SET_CONTINUATION_COMPUTATION: Unknown type {typ!r}')
    if debug > 0 and typ != 'rep_opt': print(f'RUN_TASK, step 5.1: Checking {typ!r} recovery.')
    job    = comp._job
    system = job._workflow._branch._system

    # 1) Selects the right function depending on software and typ variables; it selects the requested strategy.
    ## G16 recovery functions
    if comp.software == 'g16':
        if typ == 'scf':
            from scope.software.gaussian.g16_recovery import recover_g16_scf as get_recovery_settings
        elif typ in ['opt','rep_opt'] and comp.type == 'opt':
            from scope.software.gaussian.g16_recovery import recover_g16_opt as get_recovery_settings
        elif typ == 'ts' and comp.type == 'ts':
            from scope.software.gaussian.g16_recovery import recover_g16_ts as get_recovery_settings
        else:
            raise ValueError(f'SET_CONTINUATION_COMPUTATION: No {typ!r} recovery function for software={comp.software!r}, computation type={comp.type!r}')
    ## QE recovery functions
    elif comp.software == 'qe':
        if typ == 'scf':
            from scope.software.quantum_espresso.qe_recovery import recover_qe_scf as get_recovery_settings
        elif typ in ['opt','rep_opt'] and comp.type in ['opt','relax','vc-relax']:
            from scope.software.quantum_espresso.qe_recovery import recover_qe_opt as get_recovery_settings
        else:
            raise ValueError(f'SET_CONTINUATION_COMPUTATION: No {typ!r} recovery function for software={comp.software!r}, computation type={comp.type!r}')
    else:
        raise ValueError(f'SET_CONTINUATION_COMPUTATION: No recovery functions exist for software={comp.software!r}')

    # 2) Reuses an existing run or step before evaluating new settings.
    if typ == 'rep_opt' and comp.step >= getattr(job.job_data,'max_steps',5): 
        return None, ''

    # 3) Sets Step and Run numbers
    step = comp.step+1 if typ == 'rep_opt' else comp.step
    run  = 1           if typ == 'rep_opt' else comp.run_number+1

    exists, new_comp = job.find_computation(keyword=comp.keyword, step=step, run_number=run)
    if exists:
        if typ != 'rep_opt' and not comp.has_update:
            comp.has_update = True
            system.should_save = True
        if debug > 0: print(f'    Using existing {typ} continuation: step {step}, run {run}.')
        return new_comp, ''

    # 3) Obtains QC settings and a report from the requested strategy.
    recovery = getattr(job.job_data,'recovery','standard')
    qc_data, message = get_recovery_settings(comp, recovery=recovery, debug=debug)
    if qc_data is None:
        if comp.has_update:
            comp.has_update = False
            system.should_save = True
        return None, message

    # 4) Constructs the Computation and updates hierarchy registration flags.
    new_comp = job.add_computation(qc_data, step, comp.path, comp_keyword=comp.keyword, is_update=typ != 'rep_opt', debug=max(debug-1,0))
    new_comp.origin = f'{comp.software}_{typ}_recovery_{recovery}'
    new_comp.set_name()
    new_comp.set_paths()
    if typ != 'rep_opt': comp.has_update = True
    job.isregistered = False
    job._workflow.isregistered = False
    system.should_save = True
    if debug > 0:
        if typ == 'rep_opt': print(f'    Created optimization step {step}, run {run} from State {qc_data.istate!r}.')
        else: print(f'    Created {typ} continuation: step {step}, run {run} from State {qc_data.istate!r} (strategy={recovery!r}).')
    return new_comp, message
