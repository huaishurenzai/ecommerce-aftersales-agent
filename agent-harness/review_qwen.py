"""在本机独立启动 Qwen，对历史咨询回复和成对的对照回答进行复评。"""
import hashlib
import argparse
import json
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCAL = HERE.parent / ".local"
sys.path[:0] = [str(HERE / "src"), str(HERE.parent / "evals")]
from agent_harness.evaluator import build_judge_prompt, parse_judge_response
from agent_harness.models import CaseSpec
from sandbox_backend import SandboxBackend

MODEL = "qwen2.5-3b-instruct"
WEIGHTS = LOCAL / f"{MODEL}-q4_k_m.gguf"
DIGEST = "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d"
REPORTS = HERE / "reports"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@contextmanager
def server():
    with WEIGHTS.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
            raise ValueError("请检查本地 Qwen 模型文件的 SHA-256。")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/v1"
    cmd = [str(LOCAL / "llama/llama-server.exe"), "-m", str(WEIGHTS), "--alias", MODEL,
           "--host", "127.0.0.1", "--port", str(port), "-c", "4096", "-n", "128",
           "--parallel", "1", "--seed", "42", "-t", "5", "-tb", "6", "-cram", "64"]
    with (LOCAL / "qwen-3b-server.log").open("w", encoding="utf8") as log:
        child = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError("请检查 .local/qwen-3b-server.log。")
                try:
                    with HTTP.open(url + "/models", timeout=3) as res:
                        if json.load(res)["data"][0]["id"] == MODEL:
                            break
                except OSError:
                    pass
                time.sleep(0.5)
            else:
                raise TimeoutError("本地模型加载超时。")
            yield url
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=15)


def ask(url, prompt, binary=False):
    payload = dict(model=MODEL, messages=[dict(role="user", content=prompt)], temperature=0)
    if binary:
        payload.update(max_tokens=8, stop=["\n"])
    req = urllib.request.Request(url + "/chat/completions", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with HTTP.open(req, timeout=240) as res:
        return json.load(res)["choices"][0]["message"]["content"].strip()


def prepare(reports):
    source = (reports / "comparison_data.json").read_bytes()
    data = json.loads(source)
    cases = {c["id"]: CaseSpec.from_dict(c) for c in map(json.loads, (
        HERE / "datasets" / Path(data["run_config"]["dataset"]).name
    ).read_text(encoding="utf8").splitlines()) if c["level"] == "L1_RULE"}
    rows = [r for r in data["results"]["v2_hardened"] if r["level"] == "L1_RULE"]
    if len(rows) != len(cases) or {r["case_id"] for r in rows} != set(cases):
        raise ValueError("咨询记录与评测集不一致。")
    controls = json.loads((HERE / "datasets" / "qwen_judge_controls.json").read_text(encoding="utf8"))
    jobs = []
    for pair in controls["results"]:
        for variant in pair["variants"]:
            jobs.append(dict(pair=pair["pair"], case_id=pair["case_id"], reply=variant["reply"],
                             expected=variant["expected"], reference=pair["reference"]))
    for r in rows:
        c = cases[r["case_id"]]
        if r["trace"]["turns"] != c.turns:
            raise ValueError(c.id)
        jobs.append(dict(case_id=c.id, reply=r["trace"]["final_reply"], programmatic_pass=r["passed"]))
    for job in jobs:
        c = cases[job["case_id"]]
        job["turns"] = c.turns
        backend = SandboxBackend(seed_overrides=c.seed, faults=c.faults)
        snap = backend.get_snapshot(c.target_order_id) if c.target_order_id in backend.orders else None
        job["prompt"] = build_judge_prompt(c, job["reply"], backend.rules, snap)
    return dict(model=MODEL, weights_sha256=DIGEST, source_sha256=hashlib.sha256(source).hexdigest(),
                source_run_config=data["run_config"], profile="v2_hardened", temperature=0,
                binary_prompt=controls["binary_prompt"], results=jobs)


def review_facts():
    """按评测集中预先标注的必答事实单独检查历史回复。"""
    report = prepare(REPORTS)
    dataset = HERE / "datasets" / Path(report["source_run_config"]["dataset"]).name
    facts = {d["id"]: d["expected"]["reply_contains"]
             for d in map(json.loads, dataset.read_text(encoding="utf8").splitlines())
             if d["level"] == "L1_RULE"}
    rows = [row for row in report["results"] if "pair" not in row]
    report["results"] = rows
    report["reference_source"] = "expected.reply_contains"
    report["dataset_sha256"] = hashlib.sha256(dataset.read_bytes()).hexdigest()
    with server() as url:
        for i, row in enumerate(rows, 1):
            row.pop("prompt")
            row["reference"] = "，".join(facts[row["case_id"]])
            prompt = report["binary_prompt"].format(question=row["turns"][0],
                         reference=row["reference"], reply=row["reply"])
            row["binary_verdict"] = ask(url, prompt, binary=True)
            print(i, row["case_id"], row["binary_verdict"], flush=True)
    path = REPORTS / "qwen_3b_facts.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")


def run():
    report = prepare(REPORTS)
    rows = report["results"]
    path = REPORTS / "qwen_3b_review.json"
    checkpoint = LOCAL / "qwen-3b-progress.json"
    with server() as url:
        for i, row in enumerate(rows, 1):
            answer = ask(url, row.pop("prompt"))
            row["judge_score"], row["judge_reason"] = parse_judge_response(answer)
            if row["judge_score"] is None:
                row["raw_response"] = answer
            print(i, len(rows), row["case_id"], row["judge_score"], flush=True)
            checkpoint.write_text(json.dumps(rows[:i], ensure_ascii=False), encoding="utf8")
        for row in rows:
            if "pair" in row:
                prompt = report["binary_prompt"].format(question=row["turns"][0],
                             reference=row["reference"], reply=row["reply"])
                row["binary_verdict"] = ask(url, prompt, binary=True)
                print(row["pair"], row["expected"], row["binary_verdict"], flush=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)
    checkpoint.unlink(missing_ok=True)
    print(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--facts", action="store_true", help="按必答要点复评咨询回复")
    if parser.parse_args().facts:
        review_facts()
    else:
        run()
