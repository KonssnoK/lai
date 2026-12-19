# Art pipelines

[Image setup](ART.md) · [Approvals](TOOLS.md) · [MCP guide](AGENTS.md)

Project examples below are fragments for the project's entry in ignored `local.json`. Restart existing dashboard and MCP processes after software updates. The worker refreshes project configuration when idle.

## Execution

```json
{
  "limits": {"inputs":128,"input_mib":1024,"outputs":640,"output_mib":1024,"views":40},
  "role_steps":{"reviewer":64},
  "vision_max_tokens":524288,
  "export_png":true,
  "code_mounts":{"rules":{"path":"../rules/tools","files":["prompt_lint.py","check_rules.py","edge_check.py"]}},
  "commands":{
    "cards":["python","/code/rules/check_rules.py","--cards"],
    "pipeline":["python","tools/lai_job.py"],
    "lint_text":["python","-c","import json,sys,prompt_lint; w=prompt_lint.lint(*json.loads(sys.argv[1])); print(w); sys.exit(bool(w))"]
  }
}
```

Check `options().project_limits`. Defaults are 32 inputs, 8 outputs, 64 MiB in each direction and 6 views. Each limit accepts integers 1–1024. The per-image caps remain 32 MiB for mounted inputs and 64 MiB for outputs. Allow disk space for intermediate copies. Docker export uses temporary storage and spools the archive to disk. LAI accepts PNGs (subfolders exported flat) and an optional render plan. Individual commands and the final task output are both bounded.

**Container disk.** Each command runs in a container with a read-only root. `/tmp` is the working directory and holds the copy of the repository, plus everything the command writes inside it, such as `art/.../out/`. It is a RAM disk of 128 MiB for agent checks and 1024 MiB for script jobs. `/output` is a separate RAM disk of `output_mib` + 8 MiB, and only what is written there is exported. Script jobs print `LAI disk: /tmp N MiB free of M, /output K MiB free` at the start of their log. Write long render loops' results to `/output` or to the live folder, not into the repo copy. Drop debug images you don't need.

Each code mount snapshots the files matching its patterns under `/code/<alias>` read-only and adds that directory to PYTHONPATH. Data files such as style presets can sit beside the modules, so a module that resolves `Path(__file__).parents[1]/"styles"` finds a mount aliased `styles`. Trust and review these modules. Avoid mounting repositories with secrets. Use exact filenames for narrow access. An optional `exclude` list of patterns removes matches, for example a downloader that must not travel with the rest of a tools folder. Scripts can import the modules and use their functions on approved inputs. Python isolated mode ignores PYTHONPATH. Agents can read, search and list these files by their `/code/<alias>/` paths, and a goal that names one by file name gets its first 3000 characters (docstring, usage) in the first prompt.

Vision steps keep a rolling set of up to six images, releasing older frames under context pressure. Under the same pressure, earlier text turns are compacted while the retained image frames stay. Without an explicit `context`, a vision task's context grows to fit two views per image input, up to six frames and the configured maximum. Use adjacent views for comparisons.

For an A/B judgement, prefer `compare(project, question, views, vision_check=...)`. It sends every view in one prompt and returns one JSON verdict, with no agent loop, tools or step limit. The verdict can carry `notes`, one or two sentences on what the model looked at and why it decided. `views` holds up to six `{"path":"@alias/file.png","box":[left,top,right,bottom],"scale":1-4}` entries. A `{"diff":["@alias/a.png","@alias/b.png"],"box":...,"gain":4}` entry shows the amplified difference with measurements. Context is sized from the number of views. A failing verdict ends the task as `rejected`, with its defects in `issues`. `result` returns the verdict with its `self_reported_confidence` and `trust`, plus `measurements` for each diff view. The cumulative vision budget is distinct from context size. Step, context, cumulative token and timeout limits still apply. Use smaller tasks for independent verdicts.

Set `priority` on submit from −10 through 10. Higher values start first with FIFO ties. One LAI workflow can run alongside CPU inference. Active GPU inference finishes before yielding the GPU. Priority never interrupts a running job. `metrics().lanes` reports pending and active counts together and estimates seconds to drain from the last 20 successful jobs per lane. Unknown estimates appear without history. Different model loads, external queues, locks and pending approvals can change actual completion times.

## Rendering and lint

An owner must register the approved graphs first. Use [the graph setup](ART.md#parameterize-comfyui) and bind image slots to image-loading nodes. Use separate nodes for the source and mask. Alpha is preserved. The graph defines how channels are interpreted. A workflow entry can include these fields alongside its fixed graph and output node.

```json
{
  "parameters":{
    "init":{"type":"init","node":"1","input":"image","required":true},
    "mask":{"type":"mask","node":"2","input":"image","required":true},
    "prompt":{"type":"str","node":"3","input":"text","max_length":2000},
    "negative":{"type":"str","node":"4","input":"text","max_length":2000},
    "denoise":{"type":"float","node":"5","input":"denoise","min":0.3,"max":0.9}
  },
  "lint":{"command":"lint_text","fields":["prompt","negative"]}
}
```

Submit a creative task with a registered workflow and an array in the dashboard parameters field or via MCP. Each pass accepts only registered parameters. Passes can switch between registered graphs. The first example below uses the selected workflow.

```json
[
  {"init":"@art/start.png","mask":"@art/mask.png","denoise":0.65},
  {"workflow":"refine","parameters":{"init":"$previous:0","mask":"@art/mask2.png","denoise":0.35}}
]
```

Use `$previous` for the preceding pass's first PNG or `$previous:N` for zero-based output N. All passes share the task timeout and output limits. Up to 128 passes run sequentially. Every distinct lint command receives a JSON array of effective strings as its final argument. Nonzero exit blocks all uploads and dispatch for that chain. The example treats warning-only lint results as failures. LAI never clears ComfyUI's queue. A cancelled render already accepted by ComfyUI may complete.

To request rendering from offline Docker, write the array to `/output/render.json` (up to 64 KiB) and export flat PNGs alongside it. Use `$plan:mask.png` for a named PNG from that source task. Confirm `render_plan` in the passed result. Submit a separate creative job with the same project, a registered workflow and `plan_source` set to the source task ID. The dashboard also accepts this ID. Review the plan in Tools. LAI makes the localhost requests and Docker remains offline. Do not delete the source before dispatch.

## Network access to ComfyUI

By default every Docker command runs with `--network=none`. For a project whose scripts need to queue renders, wait for them and fetch the outputs with your own runners, set:

```json
{"network": {"comfyui": true}, "command_timeout": 900}
```

Each command run then gets its own internal Docker network. The only other member is a proxy container started from `comfy_proxy.py` on the stock Python image. The job reaches ComfyUI at `COMFYUI_URL` (`http://comfyui:8188`), also set as `COMFY_URL`. The internal network has no route to the host, other services or the internet. The proxy forwards only these calls to `host.docker.internal:8188`:

| Method | Paths (also under `/api/`) |
|---|---|
| GET | `/queue`, `/prompt`, `/history`, `/history/<id>`, `/view`, `/object_info`, `/object_info/<node>`, `/models`, `/models/<folder>`, `/system_stats`, `/embeddings`, `/extensions` |
| POST | `/prompt`, `/upload/image`, `/upload/mask` |

Everything else returns 403, including `/interrupt`, queue or history deletion, `/free`, WebSockets (poll `/history` instead) and other methods. `/prompt` requests lose `front` and `number`, so they queue at the back. Request bodies are limited to 64 MiB.

A training lock in `gpu_locks` blocks networked commands from starting. A queued script job of a networked project stays queued while a lock exists (`queue_reason` says so) and starts when training ends; host steps such as `train_lora` are not held. A later step of a job already running fails if a lock appears before it starts. The proxy also watches each lock live: its folder is mounted read-only into the proxy container, never the job. While a lock exists, `POST /prompt` returns 423 and `GET /lai/training` returns `{"busy": true}`, so a long script can poll it. When ComfyUI rejects a prompt with `value_not_in_list`, the proxy adds `lai_suggestions` to that error with up to three valid names closest to the one sent. Slashes count as backslashes, so `folder/name` finds `folder\\name`. When the only problem is the separator (ComfyUI lists `folder\\name` and the prompt sent `folder/name`), the proxy resends the prompt once with ComfyUI's spelling, so tools and their subprocesses need no path patch. LAI's `auto` profile keeps its own model on CPU while ComfyUI responds, so renders do not compete with it for VRAM. Raise `command_timeout` (default 90 seconds) for commands that wait on renders. The Docker approval shows `network: "comfyui"`. Renders queued this way share the same ComfyUI queue as everyone else, and LAI does not track them as workflow tasks.

## Script jobs

`run_script(project, command, note="", priority=0)` queues one entry of the project's `commands` as a job with no model. It runs in Docker exactly like `run(name)` inside an agent task, with the same mounts, network mode, approval and PNG export, but it takes no agent slot, reserves no context and spends no LLM steps. Up to two script jobs run at once across all projects; a top-level `"script_slots": n` (1–8) in `local.json` changes that. The limit per step is the project's `script_timeout` in seconds, which defaults to `command_timeout`. `script_timeouts` maps single command names to their own limit, for example `{"batch": 14400}`. Cancel stops the container within about a second. The job passes when the command exits 0, and its summary is the end of the command's output. PNGs may sit in subfolders of /output, up to three deep. Each is exported under its path joined by `__` (`c08/meg_s11.png` becomes `c08__meg_s11.png`). A PNG LAI cannot export (another character in its name, deeper nesting, or two paths that join to the same name) escalates the job and is named in the escalation. Besides PNGs, a job may write `/output/result.json` (JSON, up to 16 MiB). `result` returns it inline as `script_result` when it is at most 64 KiB, and otherwise as `{"file": path, "bytes": n}` pointing at the kept file. Script jobs export `/output` even when the command exits non-zero, so a check tool's report survives its failure exit. When a step times out, LAI stops its command with TERM, gives it up to 120 seconds to export `/output`, and keeps the PNGs it had finished. The task escalates with "timed out after N s", the step's limit.

**Renderers that export nothing.** List commands that must export images in the project's `"image_commands": ["round_runner"]`. A job whose steps include one of them and that exports no PNG escalates ("exported no images") even when every step exits 0. Working files do not count: PNGs whose exported name starts with `_`, such as a runner's `_prep/` masks (`_prep__mask.png`). In a project with `network: {"comfyui": true}`, such a job checks ComfyUI's `/system_stats` first and escalates at once with "ComfyUI is not running" when it does not answer.

**Copy and edit with no model.** `copies` makes job files from existing ones at submit: `run_script(project, "round_runner", args=["out/r2/runner.py"], copies={"out/r2/runner.py": {"from": "out/r1/runner.py", "edits": [{"old": "SEEDS = [1, 2]", "text": "SEEDS = [7]"}]}})`. `from` is a path in the project's working tree (untracked files included) or a `/live/<alias>/...` path. Each `old` must occur exactly once in the text as it stands after the edits before it; otherwise the call is refused and names the edit, so a stale template fails at submit and not after a render. Up to 8 copies; the results join `files` and count toward its limits. Chain a lint command with `then` if the project registers one that takes the runner from the job's files.

Options:

* `args`: up to 32 strings appended to the first command, for example `["--job", "jobs/r1.json"]`.
* `files`: up to 16 small text files (64 KiB each, 256 KiB in total) written into this job's copy of the repo at the given relative paths. A data round then needs no commit. `result` lists `file_names` only.
* `then`: up to three more registered commands run in order after the first, for example `["gate", "sheet"]`. Each later step sees every earlier step's PNGs and `result.json` read-only under `/inputs/steps/<n>/`, with n counting from 0. The chain stops at the first non-zero exit. `script_result` then maps each step name to its result.

A project can also give script jobs live read-only folders: `"live_mounts": {"art": {"path": "D:/art/out"}}` binds the folder at `/live/art`. Nothing is copied, so size does not matter and files added during the job are visible. Live mounts are read-only, except that `"writable_for": ["smoke"]` makes one writable for the named script commands only. Use that for a program that must write into its own folder, such as a game writing compiled scripts and caches; it writes the real folder, like running it locally. Agent tasks do not see live mounts by default. An agent task may read them on request: `submit(..., access={"read": ["/live/art/jobs/*.json", "/live/art/_lai_exports/*/*.png"]})`. Within the project's access ceiling the grant is immediate, and beyond it the owner approves once. The agent can then `read` text files and `view` images at those paths. Writes to live paths are never granted, and agent checks still run on snapshots. `options()` lists each project's `live_mounts`. Any project can use this: add `live_mounts` and an `access` ceiling to its entry in `local.json`. Grant one only for folders without secrets, because a networked job can send what it reads to ComfyUI. A goal may also name live files directly. A `/live/<alias>/...` path, or a checkout path that is uncommitted or gitignored but sits inside a live mount (for example a mount of the whole working tree), is requested for reading automatically, under the same ceiling and owner approval. The agent then reads it from the live tree, read-only; such files are preloaded and listed like committed ones. The deny list (credentials, keys, `.git`) still applies. A goal naming an uncommitted file that no live mount holds is still refused.

**Vision step.** `then` may include the built-in step `vision` (not a registered command). It asks the vision model yes/no questions about every PNG the earlier steps exported, skipping masks and sheets: `vision={"questions": [{"q": "Is the raised arm complete?", "pass_if": "yes", "check": "raised_arm"}], "reference": "/live/art/master.png", "model": "qwen4-lora-vision"}`. Without that argument the step uses a `vision` block from an earlier step's `result.json`, where `by_image` can give single files their own questions and reference. The step queues one internal job that checks every image in turn, with the reference shown first and the candidate last, saving progress after each image. It takes one agent slot, runs at priority 5 below its script job so ordinary work goes first, and does not count against the shared queue limit. If the vision step fails, only that step fails: earlier steps' images are still kept and published. The step's `result.json` (and `script_result.vision`) lists per image `pass` and per question `answer`, `self_reported_confidence`, `notes` and `trust`. A question's `trust` is `calibrated` only when its `check` name was measured for that model and project. Treat unverified answers as a ranking, not a verdict.

A question can look at a region: `{"q": "Are the fingers normal?", "check": "hands", "box": [x0, y0, x1, y1], "scale": 3}` is asked separately about that crop, while the other questions see the whole images. The box is in candidate pixels. A reference of another size is cropped at the same region scaled to its size, or at the question's own `"reference_box"`. The step's result also lists `finalists`: the images that passed every vision question and every earlier step that judged the same file (any earlier `result.json` with `images: [{"file", "pass"}]`, such as a gate). A sheet step can show only those, and an empty list means there is nothing to open.

**Calibrating from your own reviews.** After you review images, `label_vision(project, labels=[{"task", "image", "check", "correct_answer": "yes"|"no", "note"}])` records each verdict against the model's answer and confidence. It accepts the vision job's or the script job's ID. Verdicts are kept per project in `state/vision-labels/`, and a later verdict on the same task, image and check replaces the earlier one. They count for that model and project like a benchmark run. A check becomes `calibrated` in a confidence band once the Wilson 95% lower bound of its accuracy there reaches 95%, which takes roughly 60 or more correct answers in a row.

**Comparing vision models on your labels.** `replay_vision(project, models=[...])` asks every labelled question again, on the same images and crops, with each named vision model (`options()` lists them). Each model gets one low-priority job through the queue, so ComfyUI and the training lock keep the GPU first; a job that cannot have the GPU runs on CPU, and its report names the device. When a job ends, `result(job)["replay"]` gives accuracy per check and seconds per image. The call also returns `baseline`, the labelled model's accuracy per check. Replays do not change calibration.

**Progress.** A script command can report progress by printing lines such as `LAI_PROGRESS 12/68 route jas14` (done/total, optional note) to stdout or stderr. LAI reads them while the command runs and shows the job's `progress.percent`, which counts this step's share of the whole chain, in `result` and on the dashboard. Vision checks report images done out of the total. Agent tasks have no known total, so the dashboard shows their step count instead of a percentage.

When a job queued prompts through the proxy, `result` also reports `comfy`: the prompts queued and finished, the `gpu_seconds` they ran and the `queue_seconds` they waited, from ComfyUI's history. When a job fails, LAI deletes from ComfyUI's queue the prompts that job submitted and that are still waiting; `result` lists them as `withdrawn_prompts`. It never touches other clients' prompts or the one already rendering.

Use it for plain loops, such as a backlog that queues one render whenever ComfyUI's queue is empty. The script itself decides when to yield, for example by reading `/queue` through the proxy. LAI does not preempt anything for it. Priority orders the queue only, and a running job never gives up its slot. Exit before `script_timeout`, for example when the backlog is empty or after a fixed time, and resubmit to continue. A worker restart never holds script jobs: a draining worker still starts queued script jobs, and only agent jobs wait for the new worker. It also does not wait for running script jobs: once only script jobs remain, the old worker stops its model and hands the queue to the new one, then keeps watching its own script jobs until they end. At most `script_slots` (default two) script jobs run at once, counted across both workers. A job cut off by a worker stop is queued once more automatically.

## Human selections and installation

Open a passed task's details and choose **Request pick** beside a sheet, or call `request_delivery(task_id, kind="pick", index=0)` with its zero-based artifact index, including any patch. The owner has 24 hours to download and inspect the sheet and record a choice in Tools. Read the resulting `picks` in `result`. The selection, sheet path, hash and timestamp remain in task state. The architect maintains the project approval registry and picks log separately. LAI's pick action never writes APPROVED.md.

To enable **Review install**, map output names to relative destinations. `paths` maps exact names to files. `patterns` maps glob patterns to folders ending in `/`, and the file keeps its name. An exact path takes precedence over a pattern, and the first matching pattern wins. Unmapped outputs are skipped. The approval lists every resolved destination. Example placeholders require local replacement.

```json
{
  "install":{
    "paths":{"hero.png":"game/images/hero.png"},
    "patterns":{"face_*.png":"game/images/characters/hero/"},
    "approval_minutes":60,
    "post_commands":[["C:/approved/python.exe","-I","tools/generate.py"],["C:/approved/engine.exe",".","lint"]]
  }
}
```

The owner can also receive `request_delivery(task_id, kind="install")`. Inspect the file list, replacement hashes and commands in Tools. This decision expires after `approval_minutes` (default 5, at most 1440). Installation rechecks the plan and hashes. Only mapped PNGs are copied. Files are replaced individually. Failure can leave partial changes. Check `reviews[].installed` and `exits`. Fixed post-commands run sequentially on the host in the project root with a 180-second timeout each and your full account privileges. Trust the executable, scripts, imported modules and checkout before approving. Omit post_commands when unnecessary. A pick is independent of permission to install.

## Measuring visual review

Run `.\.venv\Scripts\python.exe bench\vision_bench.py qwen4-lora-vision --detail` while sufficient memory is available. See **Benchmarks** for scores and `state/vision-bench/<run>/<model>/result.json` for confidence groups by check. A high self-rating is not evidence of accuracy. The report flags manual review when confidence is missing or the lower 95% Wilson bound on measured accuracy is below 95%. This is a conservative reporting heuristic. Use independent, representative labels.

For local drawn adult-art review, add `--manifest path/to/labels.jsonl --project <name>`. The `check` names in the manifest become the project's calibrated checks. `options()` lists the latest results under `vision_calibration`, by model, project and confidence band. Submit a review with `vision_check=<check>`. Its verdict reports `trust: calibrated` only if that model's latest report for the project (or an untagged report) measured the check in the verdict's self-reported confidence band without flagging manual review. Otherwise `trust` is `unverified` and `reason` explains why. Treat unverified passes as candidates only.

Use one labelled case per line with one or two local images relative to the manifest. Example format only.

```json
{"check":"iris","images":["eyes.png"],"question":"Is the iris violet with a black pupil?","expected":"yes","scale":4}
{"check":"expression","images":["face.png"],"question":"Is the tongue visible?","expected":"no"}
{"check":"fingers","images":["hand.png"],"question":"How many fingers are visible? Answer with a digit.","expected":"5"}
```

Optional `box` takes the same coordinates as view. This runs locally and stores model answers. Score exact answers and inspect individual failures for refusals or invalid output. No model has been verified here as reliable on adult artwork. The built-in comparisons test synthetic marks only.

## Host LoRA training

LoRA training needs the GPU and a project's own training environment, so it runs on the host, outside the Docker sandbox. Each project needs the owner's approval for it. It is set up in `local.json`, which keeps machine paths out of the repository:

```json
"host_commands": {"train_lora": {"kind": "sdxl_lora", "python": ".../training/lora/.venv/python.exe",
  "script": ".../sd-scripts/sdxl_train_network.py", "data_root": "training/lora/characters",
  "checkpoints": "D:/src/ComfyUI/models/checkpoints", "output_dir": "D:/src/ComfyUI/models/loras/characters",
  "gpu_lock": "D:/projects/rules/out/.gpu_train.lock", "timeout": 21600}}
```

Queue it like any script job, `run_script(project, "train_lora", args=["jobs/hero.json"], files={"jobs/hero.json": "..."})`. An agent can queue it with `queue_script` when it is listed in `agent_scripts`. The config is:

```json
{"output_name": "hero_face_v1", "train_data_dir": "training/lora/characters/hero_face_v1/train",
 "pretrained_model": "waiIllustriousSDXL_v170.safetensors", "args": {"network_dim": 16, "network_alpha": 8, "cache_latents": true}}
```

- **Arguments:** `args` is an object mapping sd-scripts flags, written without `--`, to plain values. Only allowlisted flags are passed. LAI adds `--network_module networks.lora` itself, so `args` cannot set it.
- **Dataset:** it must be an existing folder under `data_root` in the repository.
- **Checkpoint:** it must be a file in `checkpoints`.
- **Output:** it goes only to `output_dir`. The job is refused if a LoRA of that name already exists there; nothing is overwritten.
- **GPU:** training waits until ComfyUI's queue is empty and no one holds the GPU lock. It then creates the lock and removes it when it ends, but only if the lock is still its own. LAI's GPU agents yield to the lock.
- **Result:** `result()` reports the saved files and the tail of `train.log`. A cancel stops the trainer.
