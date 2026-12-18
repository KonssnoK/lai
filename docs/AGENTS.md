# LAI agent manual

[Home](../README.md) · [GitHub workflow](GITHUB.md) · [Benchmarks](../MODELS.md)

## Choose the work

For a local main agent, see [Kilo Code in VS Code](VSCODE.md). The IDE provider uses interactive priority. Kilo can delegate via the same MCP tools as Codex and Claude. An IDE completion and an MCP task appear as separate dashboard records.

Open the dashboard **Tools** tab when running agents. By default the owner must review edits and Docker validation, even on finish. When `result` includes `approval`, report its kind and expiry to the owner and wait for their decision. Never approve your own requests. See [tool selection and project policies](TOOLS.md).

Give the cloud client a small task with a verifiable outcome. Let the local agent inspect files, edit and run approved checks. Keep planning, integration and final review with the client. A useful request names the project, desired behavior, limits and evidence of completion.

> Use LAI options to confirm demo is registered. Submit one debugger task using small. Ask it to read calc.py, repair addition and leave tests unchanged. Return the task ID immediately. When finished, report validation exit codes and the patch location. Fetch only the relevant log excerpt if validation fails.

The fixture is intentionally broken at HEAD. Independent review tasks on that fixture can fail the original tests. A second agent starts from the same commit, so it cannot see another task's unmerged patch.

## MCP tool reference

Call `options` before delegating in the active workspace. Use `current_project` as the explicit project argument unless the user named another target. If null, check `workspace.status` and [workspace detection](VSCODE.md#automatic-workspace-detection) before proceeding. Discovery never registers a project or grants access.

| Tool | Purpose |
| --- | --- |
| recall | Retrieve recent [project memory](MEMORY.md) or search notes and checkpoints. Pass files=true with a query to include permitted live files. |
| remember | Save a short non-sensitive decision or checkpoint shared by the project's clients. |
| options | List code version status, projects, roles, models, tools, project_tools, reasoning effort choices by model, vision support, mount aliases, workflows and parameter definitions. |
| chat | Start a [project conversation](TOOLS.md#workspaces) with project and goal. Defaults to read_only. Use result to retrieve the answer and parent_id to continue. |
| submit | Queue project and goal with optional priority (-10 to 10), plan_source, mode (default worktree), role, model, context, reasoning_effort, inputs, shared brief, tools, workflow, parameters and expected_summary. Returns a task ID. Goal and shared brief take up to 32000 characters each; together they must fit in as many characters as the job has context tokens (about a quarter of the window). |
| parallel | Submit up to eight jobs. For one project pass shared (brief text) and inputs (read-only names) once. Each job takes its own snapshots at execution time and uses its own token budget. Earlier jobs may queue if a later entry is invalid. |
| result | Get status and concise evidence by task_id. Set wait_seconds from 0 to 60 to reduce polling. A pending approval returns immediately. |
| run_script | Run one approved project command in the sandbox with no model: no agent slot, context or LLM steps. Up to two run at once across projects, for the project's `script_timeout` (default `command_timeout`). See [pipelines](PIPELINES.md#script-jobs). |
| compare | Single-shot visual check of up to six crops in one prompt with one verdict. See [pipelines](PIPELINES.md). |
| request_delivery | Ask the owner for a pick by artifact index or approval to install declared PNG targets. See [pipelines](PIPELINES.md). |
| detail | Retrieve up to 3000 characters by task_id, kind (log or patch) and offset. Review sensitive material locally. |
| cancel | Request cancellation at the next safe step. A running inference or command can take time to finish. |
| retry | Start an escalated or cancelled job in a fresh worktree at the current HEAD. Pass model to change models without resending the goal, or context to change its size. After a `Context window full` escalation it raises the context to half again what the prompt needed (in 4096-token steps, up to max_context) unless context is given. |
| profile | Set mode to auto, development, creative or mixed. This affects the shared worker. |
| metrics | Show hardware, queue, local token counts, latest inference speeds and outcomes. `code` compares the checkout with the running worker and MCP server, and `result` adds `code_warning` when either is older. Finished tasks are `passed`, `rejected` (a review that found defects), `escalated` (a failure) or `cancelled`. |
| restart_worker | Reload the worker with the checkout's code when `code.restart_needed.worker` is true. Running jobs finish first, and queued jobs wait for the new worker. Also `lai.cmd worker --restart`. |

Example arguments to parallel after registering a passing project named math with appropriate checks.

```json
{
  "jobs": [
    {"project":"math","role":"reviewer","model":"small","goal":"Read the arithmetic module and list edge cases with file paths."},
    {"project":"math","role":"developer","model":"qwen4","goal":"Handle empty input in mean according to the existing tests. Edit source only."}
  ]
}
```

The scheduler shares one loaded model. Choose the same model for concurrent inference. Different model requests wait until active tasks drain. q6 and q8 require the optional downloads in [measurement](../README.md#measurement).

## Select a role

There are three roles. Put the actual intent (debug, test, research) in the goal.

| Role | Edits | Default context | Steps | Notes |
|---|---|---|---|---|
| developer | Yes | 16384 | 32 | The default |
| reviewer | No | 8192 | 12 | For review or research. `mode="read_only"` also prevents edits for any role. |
| creative | No | 8192 | 12 | Can run approved workflows and query the ComfyUI queue |

The older names still work as aliases: debugger, tester, automation and generic mean developer, and research and analyst mean reviewer. `options()` lists `role_aliases`, `role_edits`, `role_steps` and `limits.role_context`. A task records the resolved role, and the name you used as `role_hint`.

Configure roles in one table. A project can override context and steps per role or alias with `role_context` and `role_steps`. Older global `writers`, `role_context` and `role_steps` keys still apply.

```json
{
  "roles": {"translator": {"prompt": "Translate the requested files.", "edits": true, "context": 16384, "steps": 20}},
  "projects": {"game": {"role_steps": {"automation": 40, "reviewer": 64}}}
}
```

The prototype excludes general web browsing and arbitrary host commands.

## Context and commands

Set context on submit to reserve a specific window for a job. By default reviewers and creative agents get 8192 tokens and developers get 16384. The default pool holds 32768 tokens. A 32768-token job runs alone. See [scheduling](../README.md#scheduling) for four-worker configuration. Use metrics to see reserved_context and pool.

In the project configuration add a commands map to authorize diagnostics. Each entry is a complete argument array. Example fragment

```json
{
  "commands": {
    "syntax": ["python","-m","compileall","-q","."],
    "focused": ["python","-m","unittest","tests.test_parser"]
  }
}
```

Ask the agent to run focused, fix the failure, then finish. The agent can invoke run by name, read slices with an offset, and replace a unique substring. Commands run in fresh disposable containers against the current snapshot. Their outputs go into the local task trace. They cannot substitute for the mandatory final checks. All roles with project access can use its approved commands.

## Agents that queue jobs

A project can let its agent tasks start script jobs themselves. Set `"agent_scripts": ["round_runner", ...]` in its `local.json` entry, listing approved commands; `options().agent_scripts` shows them. A worktree agent task then has a `queue_script` action, taking `name`, `args`, `files`, `then`, `vision` and `note`, just like `run_script`:

- `files` lists files of the task, such as a round folder it just wrote; their current text goes with the job.
- `then` may add `"vision"` and other listed commands.
- A task may queue up to 4 jobs. They run in the background, and queued jobs do not count toward the client queue limit.

When an agent that queued jobs finishes, LAI queues a follow-up task for the same goal:

- It carries the earlier step's edits, access and model.
- It starts only after every queued job has ended.
- Its prompt holds each job's status, summary, image names and `result.json`, vision answers included.

A goal can chain up to 4 follow-ups. `result()` shows `queued_scripts` and `follow_up` on a task, and `after` and `continuation` on its follow-up.

Choosing models:
- The agent sees each vision model's latest `replay_vision` accuracy on the project, and sets `vision.model` per job.
- `finish` may name `follow_up_model`.
- If the goal names models, the agent follows the goal.
- For writing work on CPU, use an MoE model such as `qwen4-lora` (about 10 tok/s). Dense `q38` manages about 2 tok/s on CPU.

### File tools for adapting files

- `copy(path, to)` copies a readable text file to an editable path, and counts as a write. The source can be a task file, a live name, or a granted `/live/...` path. `path` may be a list of up to 16 files, copied into the folder `to="dir/"`. The reply lists each copy's lines with paths, `sys.path`, `mkdir` or environment reads, so a port can be edited without reading the whole file.
- A granted `/live/...` folder covers every file under it.
- Reading the same part of a file a second time returns "Already read" and a push to act, instead of the text.
- `replace(path, edits=[{"old","text"}, ...])` applies several exact-string edits at once. Each `old` must occur exactly once. If one fails, none is applied.
- `read(path, lines="120-220")` returns numbered lines, up to 12000 characters. `lines="120-"` reads to the end. The older `offset` still works.
- `recall` does not show the same note twice in a task.

### Building on an earlier task

`submit(..., start_from="<task id>")` starts a worktree task at HEAD with an earlier passed task's `change.patch` applied. The earlier task must be in the same project. Its files are ordinary task files of the new task, so a round can `copy` the previous round's files without them existing on disk. The new task needs write access to those paths. Its own patch includes them, so a chain of rounds keeps building. LAI does not write these files into the project's working tree.

### Measure step

`"measure"` in `then` is built in and runs on the host, with no sandbox command:

- `measure={"patches": {"cheek": [left,top,right,bottom]}, "references": ["/live/art/.../approved.png"], "max_de": 6}`
- For every PNG it reports the median CIE Lab colour of each patch, and the dE76 to the same patch of each reference. A reference of another size gets the patch scaled to its size.
- With `max_de`, each render passes or fails. Put `measure` before `vision`, so the vision finalists must also pass the dE gate.

The results go into the job's `script_result`, which the follow-up task receives. `run_script` takes the same `measure` argument.

### Art rounds

A goal that says "art round" allows only 3 reads before the agent's first write; later reads are refused with a push to copy. Reads of the copies are free. Such a goal also makes the agent prompt include a fixed recipe:
1. Copy the last approved runner, and apply the brief's change with one multi-edit `replace`.
2. Lint.
3. `queue_script` the runner with `then: ["measure","vision"]`, then finish.
4. In the follow-up task, queue the sheet command, if it is listed in `agent_scripts`.
5. Report in at most 15 lines.

A good brief names the following:
- the model;
- the template runner and route files;
- the new round folder, with write access granted;
- the cheek patch, the approved references and the dE gate;
- the vision questions.

## Reasoning effort

Reconnect existing MCP clients after updating LAI. Call `options()` and check `reasoning_effort` for the selected model. For example, submit a task with these arguments.

```json
{"project":"demo","model":"qwen4","role":"debugger","reasoning_effort":"low","goal":"Fix addition in calc.py without changing tests."}
```

The default is `off`. Qwen4 profiles accept `off`, `low`, `high` and `xhigh`. Qwen3.8 accepts `off`, `low`, `medium` and `xhigh`. Qwen3.5 profiles use `off` or `on`. Coder and fixed workflows accept only `off`. Unsupported values are rejected. Set a common value on `parallel` or override it in each job. `retry` inherits the previous setting unless explicitly changed.

Effort is a template instruction. Actual token use varies. Higher settings can leave less room for the answer or tool action under the existing limits. Reduce effort if a task runs out of output tokens. The dashboard also offers these controls for new jobs, chat turns and retries. Follow-ups include previous questions and final answers only.

## ComfyUI

Export a trusted workflow in API format. Add it under projects → your project → workflows in local.json. Each workflow entry has graph (the exported node object), output (a string node ID yielding PNG images) and optionally size (expected width and height). Review nodes and their inputs before enabling them. Only authorize graphs safe to run as the ComfyUI user, without credentials or publication steps. Avoid embedding private metadata. The client can set only [declared parameters](ART.md). Goal text is never interpolated.

Start ComfyUI on 127.0.0.1 port 8188. Submit this example to test the included preview graph.

```json
{"project":"demo","role":"creative","goal":"Verify local preview","workflow":"diagnostic"}
```

The worker waits for GPU inference and the ComfyUI queue to drain. CPU inference can continue alongside the render. It validates completion, PNG structure, checksums and configured dimensions. Defaults allow eight PNGs totaling 64 MiB. See [pipeline limits and render passes](PIPELINES.md). Inspect artifacts in the returned local paths. Visual quality needs review. Cancellation stops local monitoring and never sends a global interrupt to ComfyUI. A submitted render may still complete. Use the returned prompt_id to locate it.

## Wait without polling

A client that can run background commands should wait on the CLI instead of calling `result` repeatedly. The command prints nothing until it returns, then prints the compact results, including `artifacts`, as a JSON list.

```powershell
.\lai.cmd wait TASK_ID [TASK_ID ...] [--any] [--timeout 3600] [--ignore-approvals]
.\lai.cmd wait --project NAME --since CURSOR [--timeout 3600]
.\lai.cmd wait --project NAME [--first] [--timeout 3600]
```

| Exit | Meaning |
|---|---|
| 0 | Every reported task passed |
| 1 | A reported task was rejected, escalated or cancelled |
| 2 | Timeout, or an unknown task ID |
| 3 | A task waits for an owner approval. Report it to the owner, then wait again with `--ignore-approvals`. |

`--any` returns as soon as the first task finishes. **To never miss a completion, loop on a cursor:** `lai.cmd wait --project NAME --since CURSOR` returns every task of the project that finished after the cursor (`0` = all, 50 per call, `more` says there are further pages), and blocks only while none has. It prints `cursor`, `finished` (compact results), `headlines` (one line per finished task, such as `ESCALATED 1d2ba1a3 developer: LoopError ...`), `running` and `queued` (with the reason). Store the cursor and pass it to the next call: completions that happen between calls, or while the client was restarted, are returned then. The MCP tool `events(project, since, wait_seconds)` is the same feed. `--project NAME` without `--since` waits until every unfinished task of the project ends, including tasks submitted meanwhile, and logs each completion to stderr; add `--first` to return at the first one.

## Interpret results

* queued means waiting for a worker, a free slot or another model to drain.
* running means the task owns a slot. Step limits use the project's role_steps (by alias or role) first, then the role's steps (32 for developer), then max_steps (12 by default). Defaults allow 65536 new tokens (uncached prompt plus generated) and 480 seconds of execution. Model startup is separate. The compact result reports `tokens` (everything sent and generated), `cached_tokens`, `new_tokens` and `generated_tokens`, plus `generated_per_second` and `new_tokens_per_second` over the task's seconds, including time spent in tools. A total-tokens rate is not reported, because it mostly measures cache reuse. `warnings` flags attached text inputs that would take more than 40% of the context. While it runs, `progress` shows the step, the last action, the files changed so far and any `loop_warning`.
* No caps: a project can set a role's `role_steps` to 0, and its own `max_tokens` and `timeout` to 0. Such a job runs until it finishes, is cancelled, fills its context window or loops. Each model call and command still gets at most an hour.
* Loops: the agent is warned once when it reads the same file at the same offset 3 times, takes 6 steps of only reads, lists and searches before writing anything, takes 12 steps without a write, run or check after that (roles that edit), or gets the same failing command output 3 times in a row. A second loop after the warning escalates the task with reason `Loop`.
* Context: a job that escalates with `Context window full` is retried once automatically with a context half again the size its prompt needed (up to max_context), from any partial work. Its record names the retry in `retried_as`.
* A file the agent made with `copy` (in this task or the one it resumes) is changed with `replace`. A whole-file `write` to it that keeps under 60% of the source's lines is refused as a rewrite (copies of 10 lines or more).
* Agents see each `agent_scripts` command's command line and the start of its script's docstring (read, never run), so a launcher's args contract belongs in that docstring.
* A step that queues jobs passes, and its follow-up task continues the goal. `result()` of such a step has `goal`: `status` (`continuing`, or the last step's status), `last_task`, `steps`, `failed_jobs` and a `note`. Its completion-feed headline reads `STEP PASSED, GOAL CONTINUING ...` instead of `PASSED`.
* `list(path)` lists one folder: a task folder, `/code/<alias>/...`, or a `/live/<alias>/...` folder within the task's read access. Without a path it lists all task files.
* passed means the configured checks succeeded. An optional expected_summary must also match exactly. For coding, inspect the patch and verify the tests cover the requested outcome. A passing compile check alone cannot establish semantic correctness.
* escalated means intervention is needed. Inspect issues, validation and the relevant local trace before retrying. Repeated failed checks stop the task. Files a failed or cancelled worktree job wrote are kept in `partial.patch`, and `retry` continues from them on the same base commit, telling the agent what is already in place. A job cut off by infrastructure (the model server connection lost, or the worker stopping) has `interrupted: true`, an escalation starting with `Interrupted:` and `retried_as`, the ID of one automatic retry that resumes its partial work. That retry carries `auto_retry_of` and is not retried again.
* cancelled means work stopped. Check local files before removing a retained worktree. `cancel_reason` says who stopped it: "Cancelled by the operator, from the dashboard (Cancel task) at 17:34:51", "... (Stop on selected tasks)", "Cancelled by an MCP client at ...", or "Cancelled by its script task <id>" for vision checks. A cancel by the operator is deliberate: do not resubmit it unasked.

## Task history and retention

**Recent tasks shows summaries.** A completed task releases its slot and context reservation. Opening the dashboard does not reload the agent's conversation into the model. The dashboard fetches summary fields for all tasks on each refresh, so its memory use and transfer size grow with the number of records. It fetches detailed logs and patches only when requested.

The shared llama.cpp server can keep model weights, allocated cache memory and reusable prompt data in RAM or VRAM. Memory use may stay high after a task finishes. The worker unloads the model after about five idle minutes.

**LAI keeps task files until you run cleanup.** Under `state/<task-id>/`, `task.json` includes the goal, summary and validation results. For coding tasks, `trace.jsonl` can contain model replies, source excerpts, tool results and test output. These records are sensitive and do not guarantee an exact replay. The `tree/` directory holds a Git worktree and `validation/` holds files copied for checks. Both can grow much larger than the logs. Patches and generated images also remain in the task directory.

On 2026-12-13, the 15 demo tasks contained about 38 KiB of files in total. Their dashboard summaries serialized to about 6 KiB. These figures exclude filesystem overhead and shared resources. They describe a tiny demo repository and do not predict memory use or storage for larger projects.

### Cleanup

`cleanup` applies this retention policy. It never touches queued or running tasks.

| Data | Retention |
|---|---|
| Task records and summaries | Kept |
| Detailed logs (`trace.jsonl`) | 30 days after completion (`--log-days`) |
| Worktrees | Removed when the task ends. A task's edits are kept only in its `change.patch` or `partial.patch`. `cleanup` removes any left over: successful ones after 24 hours (`--passed-hours`), failed or cancelled ones after 7 days (`--failed-days`) |
| Validation snapshots | Removed once the task finishes |
| Patches and generated artifacts | Kept |

```powershell
# Preview what would be removed and how much space it frees
.\lai.cmd cleanup
# Remove it
.\lai.cmd cleanup --apply
```

Worktrees are removed with `git worktree remove` from their owning repository and then pruned, so `git worktree list` stays clean. Edits that are in neither patch are not saved. Folders left behind after a dashboard deletion count as failed work.

## Diagnose a problem

Run these commands from the LAI repository.

```powershell
$p = "$PWD\.venv\Scripts\python.exe"
& $p lai.py metrics
& $p lai.py result TASK_ID
docker image inspect python:3.12-alpine --format '{{.Id}}'
nvidia-smi
```

If no worker is active, start `& $p lai.py worker` in a dedicated terminal. A stale heartbeat can also indicate startup in progress. Inspect state/worker.log and state/server.log locally. A missing model requires a matching filename in config and a complete verified download. A Docker failure requires Docker Desktop running with Linux containers and the configured image available locally.

For GPU pressure choose creative mode and wait for active jobs to finish. For low RAM free memory or select small. A benchmark lock error means the shared worker or another benchmark owns the server. Close idle clients and wait for existing work rather than killing unrelated processes.

Cloud token values stay unknown unless supplied separately. Local prompt tokens can include cached tokens. Report measured cloud usage and compare equivalent completed tasks before claiming savings.

## Cloud usage

An optional synthetic benchmark runs two signed-in cloud requests through a recent codex.exe supporting --ignore-user-config. It consumes account usage. Run it only when you intend to use cloud inference. Both sessions use fresh temporary working directories with the same instruction. The first gets the broken two-line function inline. For the second, the harness first delegates the same bug to the small CPU agent and runs Docker validation, then sends the verified correction for cloud review. The harness requires an exact match to the reference syntax tree for both final functions. Raw cloud events are processed in memory. Look for synthetic_usage in metrics. The hybrid time includes local startup, validation and cloud review. This narrow comparison excludes project exploration and cloud task planning.

```powershell
& $p bench\paired.py --use-cloud
```

### Reading throughput

The throughput.live field reports current prompt and generation rates separately across streaming requests. Prompt speed excludes cached input. Each active request contributes only its current phase. A missing rate means no recent measurement. Samples expire after 45 seconds. The dashboard samples every three seconds, so fast calls may appear only in the last completed timings. The remaining throughput fields cover a fixed five-minute window. Task counts and tokens are attributed at completion, so idle time reduces the rates. The synthetic and repository benchmarks use actual elapsed batch time. Cloud total tokens per second include cached prompt tokens and measure end-to-end processing. Output tokens per second divide generated tokens by the same elapsed time. These rates include startup and waiting. They do not measure raw server decode speed. Use the local benchmark's separate prompt and generation columns for that comparison.

For matched comparisons use two fresh Codex exec sessions with JSON output on the same task and base revision. Keep the cloud model, task, output requirements and acceptance checks identical. Run one cloud-only session and one using LAI. Include retries and final validation in each record. Store each session's JSONL in a private UTF-8 file under state. Never commit raw events. A completed Codex turn must report input_tokens and output_tokens in usage.

After both solutions pass the same checks, provide the hybrid task ID and the two files.

```powershell
& $p cloud_usage.py TASK_ID state/cloud-only.jsonl state/hybrid.jsonl --matched-passing-runs
& $p lai.py metrics
```

The importer reads usage records, stores only totals alongside the task and replaces the same pair on reimport. The paired_usage field sums input and output tokens including cached inputs once. Negative savings mean higher cloud usage. Matching and baseline correctness are operator attestations. Failed tasks, model prices and cache discounts are outside this calculation. Keep failure rates alongside these successful pairs.
