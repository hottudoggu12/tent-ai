#!/usr/bin/env python3
"""Send a coding task to the main rig's Ollama and save a proposal. Never applies changes."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_HOST = "http://mainrig-ts.example.lan:11434"
DEFAULT_MODEL = "qwen3-coder:30b"
FALLBACK_MODEL = "qwen2.5-coder:7b"
TENTAI = Path.home() / "tentai"
PROPOSALS = TENTAI / "proposals"
DEVLOG = TENTAI / "DEVLOG.md"
MAX_FILE_BYTES = 80_000
MAX_TOTAL_BYTES = 250_000
ET = ZoneInfo("America/New_York")

SYSTEM = """You are a coding assistant for Owner's TentAI project on the small Linux rig (growuser).
Write a proposal only. Do not claim you applied changes. Do not suggest running destructive commands,
reboots, or touching the grow tent hardware (heater, 4x4 ports 1/3/4/6, Home Assistant VMs, the Pi).

Return a unified diff when editing existing files (--- a/path +++ b/path).
If you are proposing a brand-new file, start with a line:
NEW FILE: relative/path
then the full file contents.

Keep the change as small as the task allows. Explain briefly at the top, then the diff or new file.
"""


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(code)


def unreachable(host: str, err: str) -> None:
    die(
        "Cannot reach Ollama at {host}.\n"
        "The main rig is probably off, still in Windows, or Ollama is only listening on localhost.\n"
        "Coding jobs run on Ubuntu at mainrig-ts.example.lan:11434 over Tailscale. "
        "Until that bind is enabled (pending a safe Ollama restart when the GPU is free), "
        "this helper cannot talk to the model.\n"
        "Detail: {err}".format(host=host, err=err)
    )


def read_text(path: Path, limit: int) -> str:
    data = path.read_bytes()
    if b"\0" in data[:4096]:
        return f"[skipped binary file: {path}]"
    if len(data) > limit:
        text = data[:limit].decode("utf-8", errors="replace")
        return text + f"\n\n[truncated after {limit} bytes; file is {len(data)} bytes]"
    return data.decode("utf-8", errors="replace")


def relpath(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(TENTAI.resolve()))
    except ValueError:
        return str(path)


def build_prompt(task: str, files: list[Path]) -> str:
    parts: list[str] = []
    parts.append("## Task\n" + task.strip() + "\n")
    total = 0
    if DEVLOG.is_file():
        dev = read_text(DEVLOG, 40_000)
        total += len(dev)
        parts.append("## DEVLOG.md (project context, newest first)\n```markdown\n" + dev + "\n```\n")
    for path in files:
        if not path.exists():
            parts.append(f"## Missing file: {path}\n")
            continue
        if not path.is_file():
            parts.append(f"## Not a file: {path}\n")
            continue
        remain = max(4_000, MAX_TOTAL_BYTES - total)
        body = read_text(path, min(MAX_FILE_BYTES, remain))
        total += len(body)
        label = relpath(path)
        parts.append(f"## File: {label}\n```\n{body}\n```\n")
        if total >= MAX_TOTAL_BYTES:
            parts.append("[further files omitted: context budget reached]\n")
            break
    parts.append(
        "Produce the proposal now. Prefer a unified diff against the paths above. "
        "Do not include secrets. Do not apply anything."
    )
    return "\n".join(parts)


def ollama_chat(host: str, model: str, prompt: str, timeout: int = 180) -> tuple[str, dict]:
    url = host.rstrip("/") + "/api/chat"
    payload = {
        "model": model,
        "stream": False,
        "keep_alive": "0s",
        "options": {"temperature": 0.2, "num_ctx": 8192},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": prompt},
        ],
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        unreachable(host, str(e.reason if getattr(e, "reason", None) else e))
    except TimeoutError as e:
        unreachable(host, f"timed out after {timeout}s ({e})")
    except OSError as e:
        unreachable(host, str(e))
    msg = (body.get("message") or {}).get("content") or body.get("response") or ""
    return msg, body


def is_oom(err: str) -> bool:
    t = err.lower()
    keys = (
        "out of memory",
        "oom",
        "requires more system memory",
        "insufficient memory",
        "cuda out of memory",
        "not enough memory",
    )
    return any(k in t for k in keys)


def slugify(task: str) -> str:
    words = re.sub(r"[^a-zA-Z0-9]+", "-", task.strip().lower()).strip("-")
    return (words[:40] or "task").strip("-")


def save_proposal(text: str) -> None:
    # unified diff
    if re.search(r"^---\s+", text, re.M) and re.search(r"^\+\+\+\s+", text, re.M):
        start = re.search(r"^---\s+", text, re.M)
        (PROPOSALS_DIR / "proposal.diff").write_text(text[start.start() :], encoding="utf-8")
        return
    fence = re.search(r"```(?:diff|patch)\n(.*?)```", text, re.S)
    if fence:
        (PROPOSALS_DIR / "proposal.diff").write_text(fence.group(1).lstrip(), encoding="utf-8")
        return
    newf = re.search(r"^NEW FILE:\s*(\S+)\s*$", text, re.M)
    if newf:
        rel = Path(newf.group(1))
        if rel.is_absolute() or ".." in rel.parts:
            (PROPOSALS_DIR / "proposed.txt").write_text(text, encoding="utf-8")
            return
        rest = text[newf.end() :].lstrip()
        if rest.startswith("```"):
            rest = re.sub(r"^```[^\n]*\n", "", rest)
            rest = re.sub(r"\n```\s*$", "\n", rest)
        dest = PROPOSALS_DIR / "new" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rest, encoding="utf-8")
        return
    (PROPOSALS_DIR / "proposed.txt").write_text(text, encoding="utf-8")


# filled in main
PROPOSALS_DIR = PROPOSALS



def gpu_locked():
    """Another job holds ~/gpu-bench.lock on the main rig during GPU benchmarks; don't run jobs then."""
    import subprocess, os
    key = os.path.expanduser("~/.config/tent/id_tentai_backup")
    try:
        r = subprocess.run(["ssh", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                            "-o", "UserKnownHostsFile=" + os.path.expanduser("~/.config/tent/known_hosts_mainpc"),
                            "mainuser@mainrig-ts.example.lan", "test -e ~/gpu-bench.lock && echo LOCKED || echo FREE"],
                           capture_output=True, text=True, timeout=10)
        return "LOCKED" in r.stdout
    except Exception:
        return False

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="tentcode",
        description="Ask the main-rig coding model for a proposal. Never applies changes.",
    )
    p.add_argument("task", help="What you want changed or added")
    p.add_argument("files", nargs="*", help="Optional existing files to include as context")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model (default: {DEFAULT_MODEL})")
    p.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Ollama base URL (default: {DEFAULT_HOST})",
    )
    p.add_argument("--timeout", type=int, default=180, help="HTTP timeout in seconds")
    args = p.parse_args(argv)
    if gpu_locked():
        print("Main rig GPU is reserved (~/gpu-bench.lock exists, GPU benchmark). Not sending the job; try again later.")
        return 3

    files = [Path(f).expanduser() for f in args.files]
    prompt = build_prompt(args.task, files)
    host = args.host
    model = args.model
    used = model
    raw = ""
    meta_err = None
    info: dict = {}

    try:
        raw, info = ollama_chat(host, model, prompt, timeout=args.timeout)
    except RuntimeError as e:
        err = str(e)
        if is_oom(err) and model != FALLBACK_MODEL:
            print(
                f"Model {model} ran out of memory; retrying with {FALLBACK_MODEL}.",
                file=sys.stderr,
            )
            used = FALLBACK_MODEL
            try:
                raw, info = ollama_chat(host, used, prompt, timeout=args.timeout)
            except RuntimeError as e2:
                die(f"Ollama error after fallback to {FALLBACK_MODEL}: {e2}")
        else:
            die(f"Ollama error: {err}")

    now = datetime.now(ET)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    outdir = PROPOSALS / f"{stamp}-{slugify(args.task)}"
    outdir.mkdir(parents=True, exist_ok=False)
    global PROPOSALS_DIR
    PROPOSALS_DIR = outdir

    (outdir / "prompt.txt").write_text(SYSTEM + "\n\n" + prompt, encoding="utf-8")
    (outdir / "output.txt").write_text(raw, encoding="utf-8")
    save_proposal(raw)
    meta = {
        "created": now.isoformat(timespec="seconds"),
        "host": host,
        "requested_model": model,
        "model_used": used,
        "task": args.task,
        "files": [str(f) for f in files],
        "eval_count": info.get("eval_count"),
        "eval_duration_ns": info.get("eval_duration"),
        "fallback": used != model,
        "error": meta_err,
        "applied": False,
    }
    (outdir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"Proposal saved to {outdir}")
    print("Nothing was applied. Review output.txt and proposal.diff (or new/), then apply by hand if you want it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
