# LAI · Local AI agents

Use local Qwen as the main coding model in [VS Code with Kilo Code](docs/VSCODE.md) or delegate repository work from Codex and Claude Code. LAI runs one shared llama.cpp server. Project tasks default to a detached Git worktree and return a patch for review.

[GitHub manual](docs/GITHUB.md) · [Agent manual](docs/AGENTS.md) · [Vision and image pipelines](docs/ART.md) · [Model choices and benchmark results](MODELS.md)

## Local dashboard

Open [LAI on port 18741](http://127.0.0.1:18741). After a reboot, start it from the LAI checkout.

```powershell
.\lai.cmd dashboard
# From another terminal, to shut it down
.\lai.cmd dashboard --stop
```

Use `--port 18743` on either command for a one-off port change, or set dashboard_port in local.json. The IDE gateway uses port 18742. The dashboard binds to IPv4 loopback only. No external scripts, fonts, proxy or cloud account are required. Keep the service on a trusted machine. Other local processes can reach it. Refresh the browser after restarting the server to renew the request token. **Restart dashboard** (in Settings, and in the notice when this dashboard runs older code than the checkout) starts it again on the current checkout and reloads the page. Running jobs and the worker continue. It works when the dashboard was started with `lai.cmd dashboard`.

* **Ask model** opens a new text chat. Choose a model, context size and [reasoning effort](docs/AGENTS.md#reasoning-effort). Enter sends up to 32000 characters, as long as the conversation fits the chosen context. Shift + Enter adds a line. Chats use the shared queue. Tools start unchecked.
* **Workspace** in a new chat lets you choose a registered project. Start with **Read-only** to inspect saved changes. Choose **Workspace write** to review and apply edits directly or **Isolated worktree** to receive a patch. **New task** defaults to isolation. See [workspace modes and MCP examples](docs/TOOLS.md#workspaces).
* **Tools** shows [requests for approval](docs/TOOLS.md). Select tools in a chat or task to let Qwen request web search, page reading or offline Python. Review each action and choose **Allow once** or **Deny**. Project edits and Docker checks also pause by default, including final validation. Host Python starts disabled.
* **Chats** lists conversations and shows replies as they arrive. Use **＋ New** to start another while a reply runs. Switch between conversations or other dashboard tabs freely. Unsent drafts stay in the current page until you reload it. Chats with the same model can generate together within the available slots and context pool. Model changes wait for active jobs to finish.
* **Tasks → Chats** lets you open an earlier turn to branch from it, or stop a queued or running reply. **Archive chat** hides the entire conversation, including its branches, once all turns finish. In **Chats → Archived**, select one or several conversations and choose **Restore** or **Delete permanently**. Deleting removes the selected conversations and their saved replies after confirmation. Archiving preserves local files and usage statistics.
* **Bulk actions** use the checkboxes in Chats or Tasks. Select all applies to the current filtered list. Stop requests cancellation for active selections. Archive and Restore apply to whole chats. Delete asks for confirmation. In Chats it removes all turns and branches of the selected conversations. In Tasks it removes just the selected history records and refuses to orphan later turns. Stop active jobs before deletion. Deleted records leave the dashboard statistics. Worktrees, project logs, patches and exported files stay on disk.
* **Chat history** stays under `state/<task-id>/`. Leave out secrets. Each turn links to the preceding task and replays its branch's questions and final replies. Keep those files to continue the chat. Context is estimated conservatively from UTF-8 bytes and includes history. Increase context or start fresh when full. Each turn allows up to 4096 generated tokens including reasoning. A passed prompt means the model answered.
* **Overview** samples CPU, RAM, GPU and VRAM every three seconds. The chart keeps 60 readings. Token throughput separates live prompt processing and generation from the five-minute averages for completed work. The chart sums live rates across active inference requests.
* **Tasks** searches execution history. Select a row to inspect the timeline, validation results, logs and artifacts. Queued time covers waiting for dispatch. Model load appears separately when LAI starts or switches the model. Older records include startup in queued time. Execution starts when the model is ready. MCP reports loading as queued with a queue_reason. Use New task to choose a project, role, model, context or approved workflow. Cancellation is cooperative. Retry creates a fresh worktree.
  Token counts show Pending until the model starts reporting progress. During generation the dashboard shows prompt tokens (including cached tokens) plus generated tokens. Each completed call uses the server's final usage totals. Completed tasks release their context reservations. Files remain on disk until removed. See [task history and retention](docs/AGENTS.md#task-history-and-retention).
* **Benchmarks** compares recorded warm and cold throughput, inference speeds and matched cloud usage. Synthetic runs are shown separately.
* **Settings** selects the default model for future jobs and changes concurrency and context limits while the queue is empty. The next job loads the requested model on demand. Saving writes just the displayed keys to state/dashboard-settings.json, overriding those keys in local.json and config.json. Profiles use the existing shared profile control.

The dashboard flags standalone vision, model, repository and pool/art smoke runs separately from queue tasks. See Benchmarks for recent vision scores.

The dashboard joins the existing worker or starts one if needed. `metrics().code.restart_needed` shows whether the worker or MCP server runs older code than the checkout. Call `restart_worker` (or `.\lai.cmd worker --restart`) to reload the worker without interrupting running jobs. Restart or reconnect MCP clients to reload their servers. Stop the dashboard and close idle MCP clients before running the exclusive inference benchmark.

## Try it on an installed machine

Open a new Codex or Claude Code session with the LAI integration enabled. Try this prompt.

> Use LAI to submit a debugger task on project demo with model qwen4. Fix add in calc.py so it sums both inputs. Wait for the result, report the test outcomes and patch path, and leave the original checkout untouched.

Inspect the queue from PowerShell in the LAI directory.

```powershell
.\lai.cmd metrics
```

The demo contains an intentional arithmetic error. A passing run produces `state/<task-id>/change.patch` and leaves the error in the original fixture so you can repeat the test. On a fresh clone complete setup first. The smoke test creates the demo repository.

## Requirements

Use Windows 11, Python 3.12, Git, Docker Desktop in Linux container mode and a CUDA-capable NVIDIA driver. Run commands from the repository root in PowerShell. Allow about 45 GB of free disk space for the two starter models, runtime, archives and environment. Optional quantizations and retained worktrees use additional space.

## Setup

```powershell
python -m venv .venv
$p = "$PWD\.venv\Scripts\python.exe"
& $p -m pip install -r requirements.txt
docker pull python:3.12-alpine
& $p install.py engine Qwen4-35B-A3B:UD-Q4_K_M Qwen3.5-4B:Q4_K_M
& $p install.py qwen4-lora
& $p -m unittest -v
& $p bench\smoke.py qwen4-lora
& $p register.py codex
# Alternative client or both
& $p register.py claude
# Optional Kilo provider and MCP setup. Back up and update global Kilo defaults.
& $p kilo.py
```

Open a new client session. Ask it to use lai options, submit a demo debugger task to fix add in calc.py, continue planning, then call result with wait_seconds 45. Request detail only on failure. Review the patch before applying it. No client receives full transcripts automatically. No model is downloaded at inference time. The installer selects a recent b-series build and verifies GitHub SHA-256 and Hugging Face LFS checksums. Keep the downloaded archives to reproduce the installed build.

Codex CLI 0.121.0 can reject an existing service_tier value of default. Add `--compat` to register.py to override the tier for those CLI commands only. Claude Code may require trusting the project before activating user-scoped integrations.

## Run from any directory

The installer, worker, model files, configuration and state are anchored to the checkout. Add its directory to your current PowerShell session while in the repository. You can then change directories and run `lai.cmd metrics` or `lai.cmd profile auto`.

```powershell
$lai = (Get-Location).Path
$env:Path = "$lai;$env:Path"
```

MCP clients store resolved absolute launch paths so a different project's working directory cannot redirect the worker. After moving the checkout, stop old sessions, recreate .venv and reinstall requirements in the new location. Run the following from the new root for existing registrations. Choose codex or claude in place of both if only one is registered.

```powershell
$p = "$PWD\.venv\Scripts\python.exe"
& $p register.py both --replace --dry-run
& $p register.py both --replace
```

Review the preview before replacing the named lai entries. Restart clients afterwards. Git worktree metadata and historical artifact paths can retain old locations. Finish tasks and preserve reviewed patches before a move. Use git worktree repair for retained worktrees in their owning projects.

## Memory and context

Open **Memory** to search project checkpoints and save notes. See [project memory](docs/MEMORY.md) for cross-session recovery, local embedding setup, deletion, retention, and IDE context accounting.

## Register a project

MCP `options` [detects the current workspace](docs/VSCODE.md#automatic-workspace-detection) by Git root. An existing repository that returns `unregistered` needs a one-time entry below before LAI can run delegated tasks there. Call `options` again after saving.

Only register trusted, local Git repositories with a committed HEAD. Put just your overrides in local.json. Objects merge recursively, including projects and models. Lists and scalar values replace their defaults. Review inherited permissions, commands and workflows before reusing a project name. The dashboard and MCP refresh project and model definitions on discovery or submission. The worker reloads them once idle. Restart clients after software updates. The following example goes inside the projects object.

```json
{
  "math": {
    "path": "../math",
    "instructions": "Preserve the public interface and follow STYLE.md.",
    "files": ["src/*.py","tests/*.py","STYLE.md"],
    "editable": ["src/*.py"],
    "image": "python:3.12-alpine",
    "checks": [["python","-m","compileall","-q","."],["python","-m","unittest","discover","-s","tests"]]
  }
}
```

Project paths resolve from the LAI checkout. The example uses a sibling directory. Absolute paths, `~/projects/math` and environment variables such as `${PROJECTS}/math` are supported. Make sure variables are available to the MCP client.

Use a prebuilt local Linux image containing sh, cp, dependencies and linters. Put lint, tests and acceptance commands in checks. Every command starts with a fresh copy. Use immutable image digests for repeatability. Match paths with forward slashes. Python fnmatch * crosses directories. Allow only non-sensitive UTF-8 files under 512000 bytes. Keep tests outside editable paths. Only committed tracked files and authorized new files are accessible through the agent. Worktrees start at HEAD, excluding uncommitted changes. A passed task means configured commands exited zero. Ensure they test the requested behavior. Human review remains necessary, particularly for research or analysis.

```powershell
& $p lai.py metrics
& $p lai.py profile creative
& $p lai.py result TASK_ID
git -C ../math apply --check "$PWD/state/TASK_ID/change.patch"
```

Apply reviewed changes separately. Concurrent patches are checked against the current checkout individually. Recheck after each application. Worktrees and records persist under state. After review, use git worktree remove on the exact task tree from the project repository. Preserve wanted patches first. No remote, push, deletion, host shell or secrets tool is granted. Operations outside the allowlist require an operator decision outside MCP.

## Scheduling

Each MCP adapter starts a worker contender. One file lock owns the queue and one llama-server. Projects share weights and separate chat histories. Model changes wait for active jobs. Cancelling is cooperative between steps. Restarted workers escalate interrupted tasks. Retry uses a new checkout. Run lai.py worker in a dedicated terminal for standalone CLI use. Keep the worker alive while tasks run.

* development prefers GPU inference. Idle ComfyUI is allowed. Queued agents fall back to CPU during training, while ComfyUI has work, or if free VRAM falls below the model estimate plus the reserve. Chats and task details show the actual device decision. Profile changes affect future dispatches. They do not migrate an in-flight reply.
* creative keeps inference on CPU. The creative role can inspect the local ComfyUI queue or run [approved workflows](docs/AGENTS.md#comfyui) on port 8188.
* auto uses CPU whenever that endpoint responds.
* mixed checks queued ComfyUI work and a VRAM reserve before dispatch. Allocation changes wait for current calls. This cannot reserve memory against unrelated programs. Switch to creative and verify GPU memory before launching a large workflow.

### Pause for the owner

`lai.cmd pause` frees the CPU without losing work. The worker starts nothing new, and queued tasks keep their place. llama-server is suspended, so running agents wait at their next model request. A request that the pause cut off is sent again. Paused time does not count against task timeouts or `wait` timeouts. The IDE endpoint answers 503 while LAI is paused. Running script jobs continue, because they mostly wait on ComfyUI and are limited to 2 CPUs each. `lai.cmd pause --background` keeps work running at Idle priority. `lai.cmd resume` restores normal operation. The same three modes are available from the MCP tool `pause`, the dashboard's CPU selector, and `owner_pause` in metrics.

When a task cannot load its model because VRAM or RAM is short, it stays queued and shows "Waiting for memory" with the free and needed amounts. It loads as soon as memory frees up, and escalates only after waiting 2 hours. VRAM is most often held by an idle ComfyUI that keeps its models loaded. The MCP tool `free_gpu` asks ComfyUI to unload them. ComfyUI keeps running and reloads them on its next prompt. The tool refuses while ComfyUI has queued or running prompts, or while a training run holds the GPU lock. Interactive IDE requests do not wait for memory; they fail at once.

Tune gpu_mb for the actual model and KV cache. The scheduler uses a unified KV cache and reserves each job's requested context until it finishes. The default pool has 32768 tokens shared by at most two agents. Each gets 16384 by default. The reviewer and creative roles default to 8192 (see [roles](docs/AGENTS.md#select-a-role)). A single 32768-token task can use the entire pool. Higher priority goes first, with FIFO ties. GPU rendering can overlap CPU inference. See [art pipelines, picks and installation](docs/PIPELINES.md). Queue capacity counts running and queued jobs together.

Example local.json for four 16K agents or one 64K agent

```json
{
  "slots": 4,
  "context": 16384,
  "context_pool": 65536,
  "max_context": 65536,
  "max_tokens": 131072,
  "queue_limit": 32,
  "roles": {"reviewer": {"context": 16384}}
}
```

The pool is allocated at server startup. Context reservations change without reloading weights. max_context limits individual requests. max_tokens limits the new work a task does across iterations: prompt tokens not served from llama.cpp's cache, plus generated tokens. Resent history that hits the cache does not count. The agent starts by estimating one token per UTF-8 byte. After each step it calibrates from the server's own prompt count, so text-heavy tasks can use more of the window. Vision tasks keep the conservative estimate. Errors say whether the context window or the token budget ran out. Use a recent llama.cpp build with --kv-unified-per-slot. The moe setting keeps routed experts on CPU. Set cpu_layers to offload only a subset to CPU and layers to limit GPU layers. An idle server releases weights after five minutes.

## Trust boundaries

Only use with trusted local clients and repositories. Git operations run as your account. Checkout filters, local Git configuration and Docker are trusted. Validation mounts a sanitized snapshot read-only, without network, credentials, Docker socket or repository metadata. A project with `"network": {"comfyui": true}` is the one exception: its commands can reach the local ComfyUI through LAI's allowlisting proxy, and nothing else (see [network access](docs/PIPELINES.md#network-access-to-comfyui)). Resource ceilings are per command. Agents can access allowlisted files, image views and approved Docker commands. Approved ComfyUI graphs run outside Docker with the privileges of ComfyUI. Do not put credentials in tasks, projects, graphs, logs, or approved images. Pattern screening is best effort. State includes full worktrees, input snapshots, prompts and debug data. Keep it private. localhost services are accessible to other local processes. Do not expose them to the LAN.

## Measurement

Stop the worker before benchmarking. Results append to state/benchmark.jsonl. Compare identical workloads. Include loading time and failed cases. The quick suite measures structured responses, tool syntax and concurrent calls. Full runs add long-context retrieval and real worktree tasks. Run several repeats with fresh processes before selecting production settings.

```powershell
& $p bench\model_bench.py --models qwen4,small --devices gpu,cpu
& $p bench\model_bench.py --quick --threads 8,12,16 --contexts 16384,32768,65536 --slots 1,2 --kv q8_0,f16
& $p install.py Qwen3.5-4B:Q6_K Qwen3.5-4B:Q8_0
& $p install.py Qwen3.8-27B:UD-Q4_K_M Qwen3-Coder-Next:Q3_K_M
& $p bench\repo_bench.py --models small --slots 1,2,4
& $p bench\repo_bench.py --models qwen4,q38,coder --slots 4 --wait 360
& $p bench_report.py --latest
& $p bench\pool_smoke.py
& $p bench\workflow_smoke.py
```

The optional q38 and coder weights require about 55 GB together. repo_bench.py uses a temporary repository populated from commit bb75418 in this checkout, so retain that Git history. It records per-task outcomes under state/repo-bench/results.jsonl on the next port above the configured server. Avoid concurrent GPU work while testing. pool_smoke.py uses CPU inference and Docker on a separate port. workflow_smoke.py needs a running, idle ComfyUI.

For measured savings use [paired usage records](docs/AGENTS.md#cloud-usage).

Add model aliases to models before benchmarking additional files. Metrics count reported local usage. To estimate savings supply baseline_cloud_tokens per successful equivalent task in local.json and cumulative measured orchestrator tokens as a number in state/cloud_tokens.json for the same cohort. Missing data stays null. An escalation is a request for intervention, not proof of actual cloud usage.

## Development

Runtime modules sit at the repository root, tests in `tests/`, and benchmarks and smoke tests in `bench/`. `lai.py` holds the MCP tools and the command line. It delegates storage to `store.py`, task execution to `runner.py`, queue admission to `scheduler.py` and agent actions to `agent.py`.

```powershell
& $p -m pip install -r requirements-dev.txt
& $p -m unittest
node --test tests\kilo-plugin.test.mjs
& $p -m ruff check .
```

Commits should leave these four checks passing. To run them on each commit, enable the bundled hook with `git config core.hooksPath .githooks`.
