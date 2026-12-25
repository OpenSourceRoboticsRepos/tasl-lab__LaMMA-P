"""Headless demo of LaMMA-P: the released scripts, unchanged, with GPT-4o replaced.

    python docker/lammap_demo.py                       parts A (planner) and B (given answers, AI2-THOR)
    python docker/lammap_demo.py --part planner        part A only, no GPU
    python docker/lammap_demo.py --part given --tasks 6.1,21
    python docker/lammap_demo.py --part llm --stage generate    local model, see run_llm.sh
    python docker/lammap_demo.py --part llm --stage execute     run those plans, no network needed

A small HTTP server on localhost takes the place of api.openai.com. Every task gets its own workspace
(a copy of scripts/, data/ and resources/) whose test file holds only that task. Results go to
DEMO_OUT, or to a temporary directory.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import answers
import dataset
import planner_check
import score

ROOT = Path(__file__).resolve().parents[1]
# Fixed text of each prompt in scripts/pddlrun_llmseparate.py and scripts/plantocode.py. Order matters.
STAGES = (("repair", "You are a Python code validator and fixer"),
          ("check", "You are a Python code validator for AI2-THOR"),
          ("code", "# Now translate the following complete plan:"),
          ("reformat", "The following subtask description needs to be reformatted"),
          ("matching", "modify and only modify the plan"),
          ("combination", "you are robot allocation expert, Your task is"),
          ("validation", "Check and return only the validated problem file."),
          ("problem", "stop generating after the Problem file generation is done."),
          ("summary", " finish the problem content summary strictly following"),
          ("decomposition", "Decompose and parallel subtasks where ever possible."),
          ("allocation", "\n# SOLUTION\n"))
SCORE = re.compile(r"SR:(\S+), TC:(\S+), GCR:(\S+), Exec:(\S+), RU:(\S+)")
KEYS = ("SR", "TC", "GCR", "Exec", "RU", "GCR2")
NEEDED = 0.866  # weighted SR of Table I, GPT-4o, compound (30 tasks, 0.93) and complex (20 tasks, 0.77)


class Server(ThreadingHTTPServer):
    """Answers POST /v1/chat/completions from `given`, or forwards to `backend`."""
    given = backend = None
    records = ()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        """Keep the demo output readable."""

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = request["messages"][-1]["content"]
        stage = next(name for name, text in STAGES if text in prompt)
        if self.server.backend:
            forward = urllib.request.Request(  # local model server, address given by the user
                self.server.backend + "/v1/chat/completions", json.dumps(request).encode(),
                {"Content-Type": "application/json"})
            with urllib.request.urlopen(forward, timeout=900) as reply:
                answer = json.load(reply)
        else:
            text = self.server.given.answer(stage, prompt)
            answer = {"id": "given", "object": "chat.completion", "created": 0, "model": "given",
                      "choices": [{"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": text}}]}
        choice = answer["choices"][0]
        self.server.records.append({"stage": stage, "prompt_characters": len(prompt), "usage": answer.get("usage"),
                                    "finish": choice.get("finish_reason"), "answer": choice["message"]["content"]})
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(command, cwd, log, env, limit):
    """Runs a released script; returns 'ok', 'crashed' or 'timeout'.

    When a plan raises, the simulator thread of the released code never ends, so the process is
    stopped 15 s after a traceback of the main thread.
    """
    with open(log, "w") as out:
        process = subprocess.Popen(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, env=env,
                                   start_new_session=True)
        end, state = time.time() + limit, "ok"
        while process.poll() is None:
            time.sleep(1)
            text = log.read_text(errors="replace")
            if state == "ok" and re.search(r"(?<!:\n)Traceback \(most recent call last\)", text):
                state, end = "crashed", min(end, time.time() + 15)
            if time.time() > end:
                state = "timeout" if state == "ok" else state
                break
        try:
            os.killpg(process.pid, signal.SIGKILL)  # also ends a simulator left behind
        except ProcessLookupError:
            pass
        process.wait()
    return "crashed" if state == "ok" and process.returncode else state


def generate(server, task, work, env, given):
    """scripts/pddlrun_llmseparate.py and scripts/plantocode.py; the plan lands in <work>/logs/<name>/."""
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    for name in ("scripts", "data", "resources"):
        shutil.copytree(ROOT / name, work / name)
    (work / "downward").symlink_to(planner_check.PLANNER.parent)
    (work / "api_key.txt").write_text("no-key")  # placeholder, the server ignores it
    (work / f"data/final_test/FloorPlan{task['floor']}.json").write_text(json.dumps(task["entry"]) + "\n")
    server.records = []
    if given:
        skills = [planner_check.robots[r - 1]["skills"] for r in task["entry"]["robot list"]]
        try:
            server.given = answers.Given(task["entry"]["object_states"], skills, work)
        except LookupError as error:  # the ground truth needs a skill that the team lacks
            return {"generate": str(error)}
    state = run([sys.executable, "scripts/pddlrun_llmseparate.py", "--floor-plan", str(task["floor"])],
                work, work / "pddlrun.txt", env, 1200)
    if state == "ok":
        state = run([sys.executable, "scripts/plantocode.py", "--logs-dir", "./logs"], work, work / "plantocode.txt",
                    env, 900)
    (work / "answers.json").write_text(json.dumps(server.records, indent=1))
    text = (work / "pddlrun.txt").read_text()
    rate = re.search(r"completion rate: (\d+)/(\d+)", text)
    row = {"generate": state, "solved": int(rate[1]) if rate else 0, "problems": int(rate[2]) if rate else 0}
    if given:
        row.update(plan_steps=server.given.steps, steps_in_prompt=server.given.shown)
    return row


def execute(work, env, task, limit, released_floor):
    """scripts/execute_plan.py; reads the line of the released scorer."""
    folder = next((work / "logs").iterdir())
    log, final = work / "execute.txt", work / "final_objects.json"
    env = dict(env, DEMO_STATE=str(final))
    if not released_floor:
        env["DEMO_FLOOR"] = str(task["floor"])
    state = run([sys.executable, "scripts/execute_plan.py", "--command", folder.name], work, log, env, limit)
    match = SCORE.search(log.read_text(errors="replace"))
    for frames in folder.glob("*/"):  # one PNG per camera and step: keep the last top view
        images = sorted(frames.glob("*.png")) if frames.is_dir() else []
        if frames.name == "top_view" and images:
            shutil.copy(images[-1], folder / "last_top_view.png")
        if images:
            shutil.rmtree(frames)
    result = dict(zip(KEYS, map(float, match.groups()))) if match else {}
    if final.is_file():
        end = json.loads(final.read_text())
        result.update(lost=len(end["lost"]), scene=end["scene"])
        if match:
            result["GCR2"] = score.recall(task["entry"]["object_states"], end["objects"])
    # execute_plan.py ends with code 0 even when the plan failed: the score line decides.
    result["state"] = "scored" if match else ("no score" if state == "ok" else state)
    return result


def benchmark(args, out):
    """Parts B and C: every chosen task, one run."""
    tasks = dataset.load(dataset.files(ROOT)[0])
    chosen = [x for x in args.tasks.split(",") if x]
    tasks = [t for t in tasks if not chosen or t["id"] in chosen or str(t["floor"]) in chosen]
    server = Server(("127.0.0.1", 0), Handler)
    server.backend = os.environ.get("DEMO_LLM_URL") if args.part == "llm" else None
    if args.part == "llm" and args.stage != "execute" and not server.backend:
        sys.exit("--part llm needs DEMO_LLM_URL, see docker/run_llm.sh")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    thor = {"platform": "CloudRendering", "width": args.size, "height": args.size}
    env = dict(os.environ, PATH=f"{ROOT / 'docker/novideo'}:{os.environ['PATH']}", PYTHONPATH=str(ROOT / "docker/hook"),
               OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", DEMO_THOR=json.dumps(thor))
    rows = []
    for task in tasks:
        work = out / f"{args.part}_{task['id']}"
        started, row = time.time(), {"id": task["id"], "task": task["entry"]["task"]}
        if args.stage != "execute":
            row.update(generate(server, task, work, env, args.part != "llm"))
        if args.stage != "generate" and any((work / "logs").glob("*/code_plan.py")):
            row.update(execute(work, env, task, args.limit, args.released_floor))
        elif args.stage == "execute":
            row["state"] = "no code"
        row["seconds"] = round(time.time() - started)
        rows.append(row)
        values = " ".join(f"{k}={row[k]}" for k in ("solved", "problems", "plan_steps", "steps_in_prompt") if k in row)
        scores = " ".join(f"{k}={row[k]:.2f}" for k in KEYS if k in row)
        print(f"[demo] {row['id']:>5} {row.get('state', row.get('generate')):8} {values} {scores} "
              f"lost={row.get('lost', '-')} {row.get('scene', '')} {row['seconds']} s  {row['task']}", flush=True)
        (out / f"results_{args.part}_{args.stage}.json").write_text(json.dumps(rows, indent=1))
    server.shutdown()
    if args.stage == "generate" or not rows:
        return None
    means = {k: sum(r.get(k, 0) for r in rows) / len(rows) for k in KEYS}
    means["TC2"] = sum(r.get("GCR2", 0) == 1 for r in rows) / len(rows)
    print(f"[demo] mean of {len(rows)} tasks: " + " ".join(f"{k}={v:.3f}" for k, v in means.items()))
    print("[demo] SR, TC, GCR, Exec, RU: released scorer (unscored runs count as 0). GCR2, TC2: docker/score.py")
    return means["TC"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", choices=("all", "planner", "given", "llm"), default="all")
    parser.add_argument("--stage", choices=("both", "generate", "execute"), default="both")
    parser.add_argument("--tasks", default="", help="comma-separated ids or floors, e.g. 21.5,6")
    parser.add_argument("--size", type=int, default=300, help="image size in pixels (released code: 1000)")
    parser.add_argument("--limit", type=int, default=400, help="seconds allowed for one plan")
    parser.add_argument("--released-floor", action="store_true", help="keep FloorPlan1 for every task")
    args = parser.parse_args()
    out = Path(os.environ.get("DEMO_OUT") or tempfile.mkdtemp(prefix="lammap_"))
    print(f"[demo] results in {out}")
    with_planner = args.part in ("all", "planner")
    good = planner_check.main() if with_planner else True
    if args.part == "planner":
        print(f"[demo] RESULT: {'PASS' if good else 'FAIL'} (part A only)")
        sys.exit(not good)
    if args.part == "all":
        args.part = "given"
    rate = benchmark(args, out)
    if args.part == "llm":
        print("[demo] local stand-in model, not GPT-4o: reported only")
        return
    if rate is not None:
        good = good and rate >= NEEDED
        what = "part A, and " if with_planner else "part B only: "
        print(f"[demo] RESULT: {'PASS' if good else 'FAIL'} ({what}TC >= {NEEDED} with given answers)")
        sys.exit(not good)


if __name__ == "__main__":
    main()
