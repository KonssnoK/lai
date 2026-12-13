# LAI agent manual

[Home](../README.md) · [GitHub workflow](GITHUB.md) · [Benchmarks](../MODELS.md)

## Choose the work

Give the cloud client a small task with a verifiable outcome. Let the local agent inspect files, edit and run approved checks. Keep planning, integration and final review with the client. A useful request names the project, desired behavior, limits and evidence of completion.

> Use LAI options to confirm demo is registered. Submit one debugger task using small. Ask it to read calc.py, repair addition and leave tests unchanged. Return the task ID immediately. When finished, report validation exit codes and the patch location. Fetch only the relevant log excerpt if validation fails.

The fixture is intentionally broken at HEAD. Independent review tasks on that fixture can fail the original tests. A second agent starts from the same commit, so it cannot see another task's unmerged patch.

## MCP tool reference

| Tool | Purpose |
| --- | --- |
| options | List project, role and model names. |
| submit | Queue project and goal with optional role, model and expected_summary. Returns a task ID. |
| parallel | Submit up to eight jobs. The queue holds at most 32 unfinished tasks. Earlier jobs may queue if a later entry is invalid. |
| result | Get status and concise evidence by task_id. Set wait_seconds from 0 to 60 to reduce polling. |
| detail | Retrieve up to 3000 characters by task_id, kind (log or patch) and offset. Review sensitive material locally. |
| cancel | Request cancellation at the next safe step. A running inference or command can take time to finish. |
| retry | Start an escalated or cancelled job in a fresh worktree at the current HEAD. |
| profile | Set mode to auto, development, creative or mixed. This affects the shared worker. |
| metrics | Show hardware, queue, local token counts, latest inference speeds and outcomes. |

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

Developer, debugger, tester, automation and generic roles can write authorized paths. Reviewer, research, analyst and creative roles are read-only by default. Research uses local documents. Creative can query ComfyUI queue depth. Automation runs approved validation commands in Docker. The prototype does not provide general web browsing, arbitrary host commands or ComfyUI workflow submission.

## Interpret results

* queued means waiting for a worker, a free slot or another model to drain.
* running means the task owns a slot. The default limits are 12 steps, 24000 total reported tokens with conservative prompt budgeting and 480 seconds of execution. Model startup is separate.
* passed means the configured checks succeeded. An optional expected_summary must also match exactly. For coding, inspect the patch and verify the tests cover the requested outcome. A passing compile check alone cannot establish semantic correctness.
* escalated means intervention is needed. Inspect issues, validation and the relevant local trace before retrying. Repeated failed checks stop the task.
* cancelled means work stopped. Check local files before removing a retained worktree.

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
