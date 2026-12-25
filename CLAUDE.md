# CLAUDE.md

LaMMA-P (ICRA 2025): one instruction for a team of robots is split into subtasks by GPT-4o, every subtask becomes
a PDDL problem for one robot domain, Fast Downward solves it, GPT-4o merges the plans and writes Python code, and
the code runs in AI2-THOR.

## Layout

- `scripts/pddlrun_llmseparate.py` - all planning stages: decomposition, allocation, summary, problem files,
  validation, Fast Downward (`run_planners`), combination, name matching. Writes `logs/<task>_plans_<date>/`.
- `scripts/plantocode.py` - GPT-4o turns `code_planpddl.py` into `code_plan.py`.
- `scripts/execute_plan.py` - joins `data/aithor_connect/*.py` and the plan into `executable_plan.py` and runs it.
- `data/aithor_connect/` - robot skills (`aithor_connect.py`) and scorer (`end_thread.py`), both from SMART-LLM.
- `data/final_test/` - tasks, one JSON object per line. Only `FloorPlan<N>.json` can be loaded.
- `data/pythonic_plans/` - few-shot prompts. `resources/robot<N>.pddl` - domains, `resources/robots.py` - skills.
- `downward/` - submodule, Fast Downward.

## Upstream use

Needs an OpenAI key in `api_key.txt`, a display and the built planner; run everything from the repository root:

```bash
python scripts/pddlrun_llmseparate.py --floor-plan 6
python scripts/plantocode.py --logs-dir ./logs
python scripts/execute_plan.py --command <folder in logs>
```

## Docker (added for the replication)

```bash
docker build -t osrr/tasl-lab__lamma-p:demo .
docker run --rm --gpus all -e NVIDIA_DRIVER_CAPABILITIES=all --network none osrr/tasl-lab__lamma-p:demo
docker run --rm --network none osrr/tasl-lab__lamma-p:demo docker/start.sh --part planner   # CPU only
```

- `docker/lammap_demo.py` - runs the unchanged scripts, one workspace per task, against a server on localhost that
  takes the place of the OpenAI API.
- `docker/answers.py` - the answers of the default demo, derived from the ground truth (no language model).
- `docker/planner_check.py` - part A: planner logs of the authors (downloaded from branch `previous` when the image is built),
  robot domains, example problems, problems derived from the data set.
- `docker/dataset.py` - loads the tasks and repairs invalid lines. `docker/score.py` - second score.
- `docker/hook/sitecustomize.py` - headless renderer, image size, floor plan of the task.
- Default: planner checks and two tasks; `--tasks all` runs the 24 tasks, `STRICT=1` puts all criteria in the exit code, `--part llm`
  uses GPT-4o with your own key (see `docker/README.md`).

AI2-THOR needs a GPU with Vulkan. Outputs go to `DEMO_OUT` or a temporary directory.
