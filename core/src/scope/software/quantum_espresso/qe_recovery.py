"""Defines selectable Quantum Espresso recovery strategies.

recover_qe_scf() and recover_qe_opt() receive the preceding Computation and
the strategy name from job_data.recovery. They return copied QC settings and
a report message. A strategy returns None in place of the settings when its
attempts are exhausted. The runner creates and submits the Computation.

get_attempt_number() supplies the next recovery attempt number for this
function's origin, counting created Computations in the same keyword/step up
to and including the current run. Other recovery types and later runs do not
count. Resubmission consumes no new attempt. Untagged older Computations do
not count. Origins include the strategy name, so each strategy has its own
attempt history. Switching back resumes that strategy's previous count.

SCF strategies have separate functions. Each fixed or random strategy shows
its QC settings in an explicit if/elif attempt_number == N block for every
attempt, followed by an else for exhaustion. This also applies when two
attempts currently draw from the same range. Adaptive mixing numbers its
beta draws separately from extensions that retain the current beta. The
standard strategy selects settings from the SCF behavior and switches to
local-TF from attempt ten.

The random strategies and adaptive beta draws copy the QC settings of run 1
for the same keyword and step. A same-beta extension copies the preceding
run. _mod_attr() keeps the QC attributes and input dictionary in sync.
istate selects the starting State and fstate selects the State receiving
the results. A report message ends with a newline and separates the output
path from the action with ' --> '.

A Job passes the same recovery name to electronic and geometry optimization
recovery. A new strategy for a relax or vc-relax Job should support both.

Keep the numbered blocks for a new SCF strategy together in its own function
and call it from recover_qe_scf(). This short inline example shows how the
attempt number selects the settings and when the strategy stops::

    elif recovery == 'two_attempts':
        qc_data = deepcopy(comp.qc_data)
        if attempt_number == 1:
            qc_data._mod_attr('mix_beta',0.2)
        elif attempt_number == 2:
            qc_data._mod_attr('mix_beta',0.1)
            qc_data._mod_attr('mix_ndim',12)
        else:
            return None, f'{comp.out_path} --> Two recovery attempts exhausted.\\n'
        message = ''

The input then selects recovery='two_attempts'. The SCF dispatcher selects
the starting geometry and requests high verbosity.
The runner calls a strategy when it needs a new continuation. It reuses an
existing continuation with its recorded QC settings.
"""
from copy import deepcopy
from decimal import Decimal
from itertools import product
from random import choice
from scope.classes_workflow import get_attempt_number

#######################################
## General Recoveries by Type of Job ##
#######################################
def recover_qe_scf(comp: object, recovery: str='standard', debug: int=0) -> tuple[object | None,str]:
    """Chooses QC settings and a starting geometry for a QE SCF recovery.

    'standard' adjusts mixing according to the last SCF cycle. 'solver_and_mixing'
    tries up to six recoveries and can extend a slowly converging SCF to 500
    iterations. 'random_mixing' varies beta. 'random_all' varies the solver,
    mixing mode, beta and history. Both allow five attempts. For relax and
    vc-relax, 'adaptive_mixing' tries two betas at each of three starting
    thresholds and extends slowly converging SCFs.
    Every SCF recovery requests high verbosity for diagnosing convergence.

    Parameters:
        comp (object): Preceding Computation in the same Job, keyword and step.
        recovery (str): Strategy selected in job_data.recovery.
        debug (int): Verbosity level.

    Returns:
        tuple[Input_data | None,str]: Copied QC settings and a report message.
            The settings select the final State as the starting geometry when it
            has coordinates. An exhausted strategy returns None and its reason.
    """
    ## Marks the origin for the selected recovery strategy.
    ## Counts its attempts
    ## And Collects all previous runs in this keyword and step (up to the current run). 
    origin         = f'qe_scf_recovery_{recovery}'
    attempt_number = get_attempt_number(comp, origin, debug=max(debug-1,0))
    runs           = [run for run in comp._job.computations if run.keyword == comp.keyword and run.step == comp.step and run.run_number <= comp.run_number]

    ## Recovery types
    if recovery == 'standard':
        return _recover_scf_standard(comp,attempt_number,debug=debug)
    elif recovery == 'solver_and_mixing':
        qc_data, message = _recover_scf_solver_and_mixing(comp,attempt_number,runs,debug=debug)
    elif recovery == 'random_mixing':
        qc_data, message = _recover_scf_random_mixing(comp,attempt_number,runs)
    elif recovery == 'adaptive_mixing':
        qc_data, message = _recover_scf_adaptive_mixing(comp,runs,debug=debug)
    elif recovery == 'random_all':
        qc_data, message = _recover_scf_random_all(comp,attempt_number,runs)
    else:
        raise ValueError(f"RECOVER_QE_SCF: Unknown recovery strategy {recovery!r}. Available: 'standard', 'solver_and_mixing', 'random_mixing', 'adaptive_mixing', 'random_all'")

    ## Requests high verbosity and uses fstate as istate when that State has coordinates.
    if qc_data is None: return None, message
    qc_data._mod_attr('verbosity','high')
    if hasattr(qc_data,'fstate') and comp.verify_state(qc_data.fstate,target='opt'):
        qc_data._mod_attr('istate',qc_data.fstate)
    if debug > 0: print(f"RECOVER_QE_SCF: {recovery} attempt {attempt_number}, diagonalization={getattr(qc_data,'diagonalization','david')}, beta={qc_data.mix_beta:g}, mode={qc_data.mix_mode}, ndim={qc_data.mix_ndim}, maxstep={qc_data.elec_maxstep}")
    return qc_data, message

#######
def recover_qe_opt(comp: object, recovery: str='standard', debug: int=0) -> tuple[object | None,str]:
    """Chooses QE settings and a starting geometry for continuing a relax or vc-relax calculation.

    Continues from the final State when it has usable geometry, otherwise from
    the initial State. Recovery runs have no fixed limit and warn from the
    tenth attempt.

    'solver_and_mixing', 'random_mixing', 'adaptive_mixing' and 'random_all'
    use this same optimization policy. Each selects its own settings for SCF recovery.

    Parameters:
        comp (object): Preceding relax or vc-relax Computation.
        recovery (str): Strategy selected in job_data.recovery.
        debug (int): Verbosity level.

    Returns:
        tuple[Input_data | None,str]: Independent QC settings and report message.
            Changes no current settings and creates no Computation.
    """
    ## Marks the origin for the selected recovery strategy.
    ## Counts its attempts
    ## And Collects all previous runs in this keyword and step (up to the current run). 
    origin         = f'qe_opt_recovery_{recovery}'
    attempt_number = get_attempt_number(comp, origin, debug=max(debug-1,0))

    ## Repetition policy: every optimization recovery follows the same recipe until max_attempts.
    max_attempts = 10

    # 0) Copies the settings for another optimization.
    qc_data = deepcopy(comp.qc_data)

    # 1) Continues from the last geometry, when available.
    if hasattr(qc_data,'fstate') and comp.verify_state(qc_data.fstate,target='opt'):
        qc_data._mod_attr('istate',qc_data.fstate)

    # 2) Warns for recovery runs; rep_opt advances to a new step and run 1.
    next_run = comp.run_number+1
    is_rep_opt = comp._job.job_setup == 'rep_opt'
    message = ''
    if not is_rep_opt and attempt_number >= max_attempts:
        message = f'Optimization remains unconverged: {comp.out_path} --> Recovery continues with run {next_run} (optimization recovery attempt {attempt_number}); review the optimization settings.\n'
    return qc_data, message


#############################
## SCF Recovery Strategies ##
#############################
def _recover_scf_standard(comp: object, attempt_number: int, debug: int=0) -> tuple[object | None,str]:
    """Adjusts mixing and the iteration limit according to the final SCF cycle and previous local-TF attempts."""
    origin = 'qe_scf_recovery_standard'
    # Changes the mixing and SCF iteration settings as follows:
    # - Oscillating SCF: halves mix_beta, rounds it to two decimals and
    #   keeps it between 0.05 and 0.20. Adds 4 to mix_ndim, keeping the
    #   result between 12 and 20. Caps elec_maxstep at 100.
    # - Slowly converging SCF: increases elec_maxstep by the larger of
    #   100 iterations or 50%, with a ceiling of 500. Keeps mixing unchanged.
    # - Unclear SCF behavior: keeps mix_beta between 0.05 and 0.10 and
    #   raises mix_ndim to at least 12. Keeps elec_maxstep unchanged.
    # - Alternative mixing: sets mix_mode='local-TF', caps mix_beta at
    #   0.10 and raises mix_ndim to at least 12. Keeps elec_maxstep unchanged.
    # Requests high verbosity and uses fstate as istate when that State has coordinates.

    # 0) Defines the attempt limits for this strategy.
    switch_to_tf_on_attempt = 10
    max_local_tf_attempts   = 5
    exhausted = f'Automatic QE SCF recovery exhausted: {comp.out_path} --> Review the electronic and SCF settings before retrying.\n'

    # 1) Counts local-TF SCF recoveries through the current run in this chain.
    local_tf_attempts = 0
    for candidate in comp._job.computations:
        if getattr(candidate,'origin',None) != origin:
            continue
        if candidate.keyword != comp.keyword or candidate.step != comp.step:
            continue
        if candidate.run_number > comp.run_number:
            continue
        if getattr(candidate.qc_data,'mix_mode','plain').lower() == 'local-tf':
            local_tf_attempts += 1
    if local_tf_attempts >= max_local_tf_attempts:
        return None, exhausted

    # 2) Reads the convergence behavior and the current settings.
    if not hasattr(comp,'output'):
        comp.create_output(debug=max(debug-1,0))

    behavior = comp.output.assess_scf_convergence(debug=max(debug-1,0))
    old_mix_beta = getattr(comp.qc_data,'mix_beta',0.7)
    old_mix_mode = getattr(comp.qc_data,'mix_mode','plain')
    old_mix_ndim = getattr(comp.qc_data,'mix_ndim',8)
    old_maxstep  = getattr(comp.qc_data,'elec_maxstep',200)
    new_mix_beta = old_mix_beta
    new_mix_mode = old_mix_mode
    new_mix_ndim = old_mix_ndim
    new_maxstep  = old_maxstep

    # 3) Chooses the settings for the next attempt.
    if attempt_number >= switch_to_tf_on_attempt and old_mix_mode.lower() != 'local-tf':
        # Uses local-TF from SCF recovery attempt 10, regardless of other retries.
        new_mix_beta = min(old_mix_beta,0.10)
        new_mix_mode = 'local-TF'
        new_mix_ndim = max(old_mix_ndim,12)

    elif behavior == 'oscillating':
        # Reduces mixing, increases its history, and caps iterations at 100.
        new_mix_beta = min(old_mix_beta*0.5,0.20)
        new_mix_beta = max(0.05,round(new_mix_beta,2))
        new_mix_ndim = max(old_mix_ndim+4,12)
        new_mix_ndim = min(new_mix_ndim,20)
        new_maxstep  = min(old_maxstep,100)

    elif behavior == 'slow':
        # Adds at least 100 iterations or 50%, with a ceiling of 500.
        new_maxstep = max(old_maxstep+100,int(old_maxstep*1.5))
        new_maxstep = min(new_maxstep,500)

    else:
        # Uses conservative mixing when the behavior cannot be classified.
        new_mix_beta = min(old_mix_beta,0.10)
        new_mix_beta = max(0.05,new_mix_beta)
        new_mix_ndim = max(old_mix_ndim,12)

    # 4) Avoids repeating unchanged settings: switches mode early or stops.
    old_settings = (old_mix_beta,old_mix_mode,old_mix_ndim,old_maxstep)
    new_settings = (new_mix_beta,new_mix_mode,new_mix_ndim,new_maxstep)
    if new_settings == old_settings:
        if old_mix_mode.lower() == 'local-tf':
            return None, exhausted
        new_mix_beta = min(old_mix_beta,0.10)
        new_mix_mode = 'local-TF'
        new_mix_ndim = max(old_mix_ndim,12)

    # 5) Copies the settings and applies only the selected changes.
    qc_data = deepcopy(comp.qc_data)
    qc_data._mod_attr('mix_beta',new_mix_beta)
    qc_data._mod_attr('mix_mode',new_mix_mode)
    qc_data._mod_attr('mix_ndim',new_mix_ndim)
    qc_data._mod_attr('elec_maxstep',new_maxstep)
    qc_data._mod_attr('verbosity','high')

    # 6) Continues from the last geometry, when available.
    if hasattr(qc_data,'fstate') and comp.verify_state(qc_data.fstate,target='opt'):
        qc_data._mod_attr('istate',qc_data.fstate)
    if debug > 0: print(f'RECOVER_QE_SCF: {behavior}; beta={new_mix_beta:g}, mode={new_mix_mode}, ndim={new_mix_ndim}, maxstep={new_maxstep}')
    return qc_data, ''

######
def _recover_scf_solver_and_mixing(comp: object, recovery_number: int, runs: list, debug: int=0) -> tuple[object | None,str]:
    """Selects the next solver and mixing trial within a budget of six recoveries.

    A slowly decreasing SCF error warrants a longer trial when fewer than 500
    iterations were allowed. That trial must still meet the SCF threshold.
    It uses one recovery and leaves the next numbered mixing attempt available.
    """

    def _solver_and_mixing_attempt(comp: object, attempt_number: int, runs: list) -> object | None:
        """Builds the QC settings for one numbered mixing trial. Iteration-only retries are counted separately."""
        qc_data = deepcopy(comp.qc_data)
        if attempt_number == 1:
            # Keeps the solver, mixing mode and history. Tries 0.50 or the next available larger beta.
            previous_betas = [run.qc_data.mix_beta for run in runs]
            available = _available_mixing_betas(previous_betas, beta_range=(0.50,0.80))
            if not available: return None
            qc_data._mod_attr('mix_beta',available[0])

        elif attempt_number == 2:
            # Davidson with local-TF screening and a short history.
            qc_data._mod_attr('diagonalization','david')
            qc_data._mod_attr('mix_mode','local-TF')
            qc_data._mod_attr('mix_beta',0.05)
            qc_data._mod_attr('mix_ndim',4)

        elif attempt_number == 3:
            # Stronger plain mixing with a longer history.
            qc_data._mod_attr('diagonalization','david')
            qc_data._mod_attr('mix_mode','plain')
            qc_data._mod_attr('mix_beta',0.20)
            qc_data._mod_attr('mix_ndim',12)

        elif attempt_number == 4:
            # Strong damping with local-TF screening.
            qc_data._mod_attr('diagonalization','david')
            qc_data._mod_attr('mix_mode','local-TF')
            qc_data._mod_attr('mix_beta',0.02)
            qc_data._mod_attr('mix_ndim',4)

        elif attempt_number == 5:
            # Plain mixing with a short history.
            qc_data._mod_attr('diagonalization','david')
            qc_data._mod_attr('mix_mode','plain')
            qc_data._mod_attr('mix_beta',0.05)
            qc_data._mod_attr('mix_ndim',4)

        elif attempt_number == 6:
            # Uses conjugate gradients as the final fallback.
            qc_data._mod_attr('diagonalization','cg')
            qc_data._mod_attr('mix_mode','local-TF')
            qc_data._mod_attr('mix_beta',0.02)
            qc_data._mod_attr('mix_ndim',4)

        else:
            return None
        return qc_data

    exhausted = f"QE SCF recovery strategy 'solver_and_mixing' exhausted: {comp.out_path} --> No further automatic SCF recovery.\n"
    if recovery_number > 6: return None, exhausted

    if not hasattr(comp,'output'): comp.create_output(debug=max(debug-1,0))
    behavior = comp.output.assess_scf_convergence(debug=max(debug-1,0))
    old_maxstep = getattr(comp.qc_data,'elec_maxstep',200)
    if behavior == 'slow' and old_maxstep < 500:
        qc_data = deepcopy(comp.qc_data)
        qc_data._mod_attr('elec_maxstep',500)
        return qc_data, ''

    # Count a mixing trial only when this strategy actually changed the settings.
    runs = sorted(runs, key=lambda run: run.run_number)
    tried_settings = set()
    for previous, retry in zip(runs,runs[1:]):
        if getattr(retry,'origin',None) != 'qe_scf_recovery_solver_and_mixing': continue
        settings = _mixing_settings(retry.qc_data)
        if settings != _mixing_settings(previous.qc_data): tried_settings.add(settings)

    # The first mixing trial changes beta alone. Later trials use fixed combinations.
    first_trial = 2 if tried_settings else 1
    tried_settings.add(_mixing_settings(comp.qc_data))
    for mixing_trial in range(first_trial,7):
        qc_data = _solver_and_mixing_attempt(comp,mixing_trial,runs)
        if qc_data is None or _mixing_settings(qc_data) in tried_settings: continue
        qc_data._mod_attr('elec_maxstep',max(200,old_maxstep))
        return qc_data, ''
    return None, exhausted

######
def _recover_scf_random_mixing(comp: object, attempt_number: int, runs: list) -> tuple[object | None,str]:
    """Draws a new mixing beta for the original SCF settings, with up to five attempts."""
    if attempt_number == 1:
        beta_range   = (0.20,0.80)
        elec_maxstep = 300

    elif attempt_number == 2:
        beta_range   = (0.20,0.80)
        elec_maxstep = 300

    elif attempt_number == 3:
        beta_range   = (0.20,0.80)
        elec_maxstep = 300

    elif attempt_number == 4:
        beta_range   = (0.20,0.80)
        elec_maxstep = 300

    elif attempt_number == 5:
        beta_range   = (0.20,0.80)
        elec_maxstep = 300
    else:
        return None, f"{comp.out_path} --> Five 'random_mixing' QE SCF recovery attempts exhausted.\n"

    qc_data = _original_scf_settings(comp)
    if qc_data is None: return None, f"{comp.out_path} --> 'random_mixing' requires the QC settings from run 1 of this keyword and step.\n"
    tried_betas = [qc_data.mix_beta]
    for run in runs:
        if getattr(run,'origin',None) == 'qe_scf_recovery_random_mixing': tried_betas.append(run.qc_data.mix_beta)
    available = _available_mixing_betas(tried_betas,beta_range)
    if not available: return None, f"{comp.out_path} --> No well-separated mixing_beta remains.\n"

    qc_data._mod_attr('mix_beta',choice(available))
    qc_data._mod_attr('elec_maxstep',elec_maxstep)
    return qc_data, ''

######
def _recover_scf_adaptive_mixing(comp: object, runs: list, debug: int=0) -> tuple[object | None,str]:
    """Extends a promising SCF or tries a fresh beta and threshold pair for a QE relaxation.

    Draws up to two betas per threshold pair, separated from tried values
    by at least 0.10. Each draw starts with 100 iterations. Same-beta
    extensions raise that limit to at most 500. Returns None and a message
    when the strategy is exhausted or the Computation is unsuitable.
    """
    if comp.type not in ['relax','vc-relax']:
        return None, f"{comp.out_path} --> 'adaptive_mixing' requires a QE relax or vc-relax calculation.\n"

    # Gives a steadily improving SCF more iterations with its current settings.
    if not hasattr(comp,'output'): comp.create_output(debug=max(debug-1,0))
    behavior    = comp.output.assess_scf_convergence(debug=max(debug-1,0))
    old_maxstep = comp.qc_data.elec_maxstep
    if behavior == 'slow' and old_maxstep < 500:
        qc_data = deepcopy(comp.qc_data)
        maxstep = min(max(old_maxstep+100,int(old_maxstep*1.5)),500)
        qc_data._mod_attr('elec_maxstep',maxstep)
        if debug > 0: print(f'RECOVER_QE_SCF: Extending the same beta from {old_maxstep} to {maxstep} iterations.')
        return qc_data, ''

    # Counts beta changes made by this strategy. Extending the same beta leaves the count unchanged.
    origin         = 'qe_scf_recovery_adaptive_mixing'
    attempt_number = 1
    runs           = sorted(runs,key=lambda run: run.run_number)
    for previous, retry in zip(runs,runs[1:]):
        if getattr(retry,'origin',None) == origin and retry.qc_data.mix_beta != previous.qc_data.mix_beta:
            # Earlier chains used one draw per threshold. Resume at the threshold they reached.
            if retry.qc_data.elec_conv == 1e-7:   attempt_number = max(attempt_number,3)
            elif retry.qc_data.elec_conv == 1e-6: attempt_number = max(attempt_number,5)
            attempt_number += 1

    # Sets the allowed beta range and thresholds for each draw.
    # Each new beta starts at 100 iterations and can reach a threshold of 1e-10 Ry during BFGS.
    if attempt_number == 1:
        beta_range = (0.40,0.80)
        elec_conv  = 1e-8
        upscale    = 100
    elif attempt_number == 2:
        beta_range = (0.30,0.80)
        elec_conv  = 1e-8
        upscale    = 100
    elif attempt_number == 3:
        beta_range = (0.20,0.80)
        elec_conv  = 1e-7
        upscale    = 1000
    elif attempt_number == 4:
        beta_range = (0.20,0.80)
        elec_conv  = 1e-7
        upscale    = 1000
    elif attempt_number == 5:
        beta_range = (0.20,0.80)
        elec_conv  = 1e-6
        upscale    = 10000
    elif attempt_number == 6:
        beta_range = (0.20,0.80)
        elec_conv  = 1e-6
        upscale    = 10000
    else:
        return None, f"{comp.out_path} --> 'adaptive_mixing' QE SCF beta trials exhausted.\n"

    qc_data = _original_scf_settings(comp)
    if qc_data is None: return None, f"{comp.out_path} --> 'adaptive_mixing' requires the QC settings from run 1 of this keyword and step.\n"
    tried_betas = [qc_data.mix_beta,comp.qc_data.mix_beta]
    for run in runs:
        if getattr(run,'origin',None) == origin: tried_betas.append(run.qc_data.mix_beta)
    beta_separation = 0.10
    available = _available_mixing_betas(tried_betas,beta_range=beta_range,min_separation=beta_separation)
    if not available: return None, f"{comp.out_path} --> No mixing_beta in {beta_range} at least {beta_separation:.2f} from the tried values remains.\n"

    # Draws from a largest mutually spaced set so early draws leave room for later trials.
    spaced_betas = [available[0]]
    for beta in available[1:]:
        if round(beta-spaced_betas[-1],2) >= beta_separation: spaced_betas.append(beta)
    qc_data._mod_attr('mix_beta',choice(spaced_betas))
    qc_data._mod_attr('elec_maxstep',100)
    qc_data._mod_attr('elec_conv',elec_conv)
    qc_data._mod_attr('upscale',upscale)
    if debug > 0: print(f'RECOVER_QE_SCF: Beta trial {attempt_number}/6 sets elec_conv={elec_conv:g} Ry and upscale={upscale}.')
    return qc_data, ''

######
def _recover_scf_random_all(comp: object, attempt_number: int, runs: list) -> tuple[object | None,str]:
    """Draws an untried solver, mixing mode, beta and history for the original SCF settings."""
    if attempt_number == 1:
        solvers      = ('david','cg')
        mixing_modes = ('plain','local-TF')
        beta_range   = (0.20,0.80)
        histories    = (4,8,12)
        elec_maxstep = 300

    elif attempt_number == 2:
        solvers      = ('david','cg')
        mixing_modes = ('plain','local-TF')
        beta_range   = (0.20,0.80)
        histories    = (4,8,12)
        elec_maxstep = 300

    elif attempt_number == 3:
        solvers      = ('david','cg')
        mixing_modes = ('plain','local-TF')
        beta_range   = (0.20,0.80)
        histories    = (4,8,12)
        elec_maxstep = 300

    elif attempt_number == 4:
        solvers      = ('david','cg')
        mixing_modes = ('plain','local-TF')
        beta_range   = (0.20,0.80)
        histories    = (4,8,12)
        elec_maxstep = 300

    elif attempt_number == 5:
        solvers      = ('david','cg')
        mixing_modes = ('plain','local-TF')
        beta_range   = (0.20,0.80)
        histories    = (4,8,12)
        elec_maxstep = 300

    else:
        return None, f"{comp.out_path} --> Five 'random_all' QE SCF recovery attempts exhausted.\n"

    qc_data = _original_scf_settings(comp)
    if qc_data is None: return None, f"{comp.out_path} --> 'random_all' requires the QC settings from run 1 of this keyword and step.\n"
    tried = {_mixing_settings(run.qc_data) for run in runs}
    combinations = product(solvers, mixing_modes, _available_mixing_betas(beta_range=beta_range), histories)
    available = [settings for settings in combinations if settings not in tried]
    if not available: return None, f"{comp.out_path} --> All random_all solver and mixing combinations have been tried.\n"

    solver, mode, beta, ndim = choice(available)
    qc_data._mod_attr('diagonalization',solver)
    qc_data._mod_attr('mix_mode',mode)
    qc_data._mod_attr('mix_beta',beta)
    qc_data._mod_attr('mix_ndim',ndim)
    qc_data._mod_attr('elec_maxstep',elec_maxstep)
    return qc_data, ''


#############
## Helpers ##
#############
def _original_scf_settings(comp: object) -> object | None:
    """Copies run 1's QC settings with the current run's initial and final State names."""
    found, original = comp._job.find_computation(keyword=comp.keyword,step=comp.step,run_number=1)
    if not found: return None
    qc_data = deepcopy(original.qc_data)
    for setting in ('istate','fstate'):
        if hasattr(comp.qc_data,setting): qc_data._mod_attr(setting,getattr(comp.qc_data,setting))
    return qc_data

def _mixing_settings(qc_data: object) -> tuple:
    """Returns the solver, mixing mode, beta and history for comparing QE inputs."""
    solver = getattr(qc_data,'diagonalization','david').lower()
    mode   = qc_data.mix_mode.lower()
    if solver == 'davidson': solver = 'david'
    if mode == 'local-tf': mode = 'local-TF'
    return solver, mode, qc_data.mix_beta, qc_data.mix_ndim

def _available_mixing_betas(tried_betas: list | tuple=(), beta_range: tuple=(0.20,0.80), min_separation: float=0.05) -> list:
    """Returns beta values on a 0.02 grid that meet the minimum separation from every tried value."""
    # Compare in hundredths to accept candidates exactly at the minimum distance.
    separation = 100 * Decimal(str(min_separation))
    tried = [100 * Decimal(str(beta)) for beta in tried_betas]
    available = []
    lower, upper = beta_range
    for value in range(round(100*lower),round(100*upper)+1,2):
        if all(abs(value - old) >= separation for old in tried):
            available.append(value / 100)
    return available
