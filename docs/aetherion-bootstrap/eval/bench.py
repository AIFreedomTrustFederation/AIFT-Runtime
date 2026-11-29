"""Aetherion model evaluation harness: real llama-server CPU inference, 12 sanity prompts.

Usage: LLAMA_SERVER=/path/llama-server python3 bench.py MODEL.gguf LABEL [THREADS]
"""
import json, sys, time, re, os
from pathlib import Path
# Run from an AIFT-Runtime checkout that contains runtime/bootstrap (PR #22), or set AETHERION_BOOTSTRAP_SRC.
sys.path.insert(0, os.environ.get('AETHERION_BOOTSTRAP_SRC', 'runtime/bootstrap'))
from aetherion_bootstrap import service

BIN = Path(os.environ.get('LLAMA_SERVER', 'llama-server'))
PROMPTS = [
 ("arith", "What is 17 multiplied by 23? Answer with just the number.", lambda t: "391" in t),
 ("capital", "What is the capital of Australia? Answer in one word.", lambda t: "canberra" in t.lower()),
 ("json", 'Return only a JSON object with keys "name" (string "Aetherion") and "local" (boolean true). No other text.',
  lambda t: _json_ok(t)),
 ("logic", "All bloops are razzies and all razzies are lazzies. Are all bloops lazzies? Answer yes or no.", lambda t: t.strip().lower().startswith("yes") or re.search(r"\byes\b", t.lower()) is not None and "no" not in t.lower()[:3]),
 ("translate", "Translate to Spanish: 'Good morning, friend.' Reply with only the translation.", lambda t: "buenos d" in t.lower() and "amig" in t.lower()),
 ("code", "Write a Python function reverse_string(s) that returns the reversed string. Only code.", lambda t: "def reverse_string" in t and ("[::-1]" in t or "reversed(" in t)),
 ("count", "List the first five prime numbers separated by commas.", lambda t: re.findall(r"\d+", t)[:5] == ["2", "3", "5", "7", "11"]),
 ("speed", "A train travels 60 km in 1.5 hours. What is its average speed in km/h? Answer with just the number.", lambda t: re.search(r"\b40(\.0+)?\b", t) is not None),
 ("compare", "Which number is larger: 9.11 or 9.9? Answer with just the number.", lambda t: "9.9" in t and "9.11" not in t),
 ("planet", "Which planet is closest to the Sun? Answer in one word.", lambda t: "mercury" in t.lower()),
 ("backwards", "Spell the word 'local' backwards. Answer with just the result.", lambda t: "lacol" in t.lower()),
 ("instruct", "Reply with exactly the word READY in capital letters and nothing else.", lambda t: t.strip().strip(".").strip() == "READY"),
]

def _json_ok(t):
    m = re.search(r"\{.*\}", t, re.S)
    if not m: return False
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return False
    return d.get("name") == "Aetherion" and d.get("local") is True

def rss(pid):
    out = {}
    for line in open(f"/proc/{pid}/status"):
        if line.startswith(("VmRSS", "VmHWM")):
            k, v = line.split(":"); out[k] = int(v.split()[0]) // 1024
    return out

def main(model, label, threads=4, port=18181):
    tmp = Path(os.environ.get('BENCH_OUT', '.')) / f'run-{label}'; tmp.mkdir(parents=True, exist_ok=True)
    key = tmp / 'key'; key.write_text('benchkey\n')
    t0 = time.monotonic()
    res = service.start(BIN, Path(model), port, key, tmp / 'server.log', tmp / 'pid', 600, ctx_size=2048, threads=threads, extra=(sys.argv[4].split() if len(sys.argv) > 4 else None))
    load_s = time.monotonic() - t0
    if not res.get('ready'):
        print(json.dumps({'label': label, 'error': res})); return
    pid = res['pid']; mem_loaded = rss(pid)
    results = []; gen_tps = []; pp_tps = []
    for pid_, prompt, check in PROMPTS:
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 160, "temperature": 0, "seed": 1}
        t = time.monotonic()
        st, out = service.http_json(f"http://127.0.0.1:{port}/v1/chat/completions", token="benchkey", body=body, timeout=600)
        el = time.monotonic() - t
        text = out["choices"][0]["message"]["content"] if st == 200 else f"HTTP {st}"
        tm = out.get("timings", {})
        gen_tps.append(tm.get("predicted_per_second") or 0); pp_tps.append(tm.get("prompt_per_second") or 0)
        results.append({"id": pid_, "pass": bool(check(text)), "tokens": tm.get("predicted_n"), "seconds": round(el, 2), "text": text[:160]})
    mem_after = rss(pid)
    service.stop(tmp / 'pid')
    summary = {"label": label, "model": os.path.basename(model), "size": os.path.getsize(model), "threads": threads,
               "load_seconds": round(load_s, 1), "rss_mib_loaded": mem_loaded.get("VmRSS"), "peak_rss_mib": mem_after.get("VmHWM"),
               "gen_tps_median": round(sorted(gen_tps)[len(gen_tps)//2], 2), "gen_tps_min": round(min(gen_tps), 2), "gen_tps_max": round(max(gen_tps), 2),
               "prompt_tps_median": round(sorted(pp_tps)[len(pp_tps)//2], 1),
               "quality_pass": sum(r["pass"] for r in results), "quality_total": len(results), "results": results}
    json.dump(summary, open(tmp / 'summary.json', 'w'), indent=2)
    print(json.dumps({k: v for k, v in summary.items() if k != 'results'}))
    for r in results: print("  ", r["id"], "PASS" if r["pass"] else "FAIL", r["tokens"], repr(r["text"][:90]))

if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 4)
