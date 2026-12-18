# Vision and image pipelines

[Agent manual](AGENTS.md) · [Home](../README.md)

Call `options()` from the LAI MCP client first. Use an authorized project and model. If the project requires a named cloud reviewer or human approval, keep that gate. The local vision model provides preliminary feedback. It cannot grant approval on someone else's behalf.

## Install from PowerShell

Run from the checkout after the normal setup. Choose `vision` for Qwen3.5-4B or `qwen4-vision` for Qwen4-35B-A3B. They reuse the weights of `small` and `qwen4` respectively. Each requires its own projector. The following commands assume the Qwen4 UD-Q4_K_M shards are already installed.

```powershell
$p = ".\.venv\Scripts\python.exe"
& $p -m pip install -r requirements.txt
& $p install.py Qwen3.5-4B:Q4_K_M Qwen3.5-4B:mmproj
& $p install.py Qwen4-35B-A3B:mmproj
Get-Content Dockerfile.art -Raw | docker build -t lai-art:3 -
& $p bench\art_smoke.py
& $p bench\art_smoke.py --model qwen4-vision
& $p bench\vision_bench.py
```

The smoke tests use CPU inference on port 18190, a synthetic image and Docker. They check a color verdict and PNG export. The [vision benchmark](../MODELS.md#vision-checks) runs sequentially on port 18191 and stores reports under `state/vision-bench/`. Run it while LAI is idle to leave enough RAM for the separate server. For a non-generative preview on an idle ComfyUI instance run `& $p bench\workflow_smoke.py`.

## Register a project

Merge this example into ignored `local.json`. Adjust repository, input and training lock paths for your machine.

```json
{
  "gpu_locks": ["../training/out/.gpu_train.lock"],
  "projects": {
    "studio": {
      "path": "../studio",
      "files": ["tools/*.py", "docs/*.md"],
      "editable": ["tools/lai_job.py"],
      "role_steps": {"automation": 32},
      "mounts": {
        "art": {"path": "../studio/art/out", "files": ["approved/*.png", "notes/*.md"]}
      },
      "output_dir": "state/exports/studio",
      "image": "lai-art:3",
      "export_png": true,
      "commands": {"pipeline": ["python", "tools/lai_job.py"]},
      "checks": [["python", "-m", "compileall", "-q", "."]]
    }
  }
}
```

Root paths can be checkout-relative or absolute like `D:/projects/studio`. Match slash-separated relative names with case-sensitive Python fnmatch. A single star crosses directories. `tools/*.py` matches both `tools/a.py` and `tools/render/a.py`. The extra slash in `tools/**/*.py` requires at least one nested directory. A mount has its own root. Never authorize a parent containing private material. All project agents can attach any matching file by name.

Use `@art/approved/run/a.png` in a task. The agent can attach additional known names and read mounted text. Inputs are copied into private task state and exposed read-only at `/inputs/@art/approved/run/a.png` in Docker. No live directory bind is granted to agent tasks. Script jobs can opt in to one, see [live mounts](PIPELINES.md#script-jobs). Default limits are 32 inputs and 64 MiB of snapshots. See [batch configuration, pipelines and review](PIPELINES.md). Keep files unchanged during a batch. Shared briefs and input lists save client repetition. Every task still reads and processes its own data.

## Review a photo or compare images

Example MCP submit arguments

```json
{"project":"studio","role":"reviewer","model":"qwen4-vision","context":16384,
 "inputs":["@art/approved/run/a.png","@art/approved/reference.png"],
 "goal":"View both images. Check alignment against the reference. Inspect the first image again with box [10,10,90,90] at scale 4. Report visible defects."}
```

The agent's `view(path, box, scale)` uses left, top, right, bottom pixel coordinates with exclusive right and bottom edges. Omit the box for the full frame. `diff(a, b, box, scale, gain)` renders the absolute difference of two equally sized images or crops, amplified by `gain` (1 to 16, default 4). Black means identical. It also reports measurements: `mean_abs_difference`, `changed_fraction` and `changed_box` (pixels above a threshold of 16). `result` lists them under `measurements`, one entry per diff.

Add `mode="edges"` to compare outlines only, so a repainted shading change drops out. Edges only in `a` show red, edges only in `b` green, and shared edges grey. The measurements report `only_a_fraction`, `only_b_fraction`, `changed_box`, and each image's `a_outline_box` and `b_outline_box`. Compare the outline boxes for direction: a taller `b_outline_box` within the same crop means a longer shape in `b`. Prefer it, or a measuring project command, for small shape and position changes. Integer scaling ranges from 1 to 4. Use crops for detailed inspection. By default up to six views are allowed, with a 32 megapixel source limit, 8 megapixels per view and 2048 model image tokens per view. Model encoding can downsample the image. Every explicitly supplied image needs a view. A negative verdict ends the task as `rejected`, with the defects in `issues`. That is a normal review outcome, and `escalated` is reserved for real failures such as budgets, refusals or invalid output. Inspect `verdict.pass`, `defects`, `self_reported_confidence` and `trust`. The model rates its own confidence, which is not evidence of accuracy. `trust` stays `unverified` unless the task names a `vision_check` and a calibration run measured that check (see [Measuring visual review](PIPELINES.md#measuring-visual-review)).

## Run an image script

Ask an automation agent to write `tools/lai_job.py`, use the named `pipeline` command, and save `/output/sheet.png`. Include the exact input names. Only configured commands run. The example's mandatory compile check alone does not run the script. Verify the expected files in `artifact_info` and inspect the previews in dashboard task details.

Each command gets fresh temporary output storage. Default limits allow eight PNG files totaling 64 MiB with simple names using letters, numbers, underscores or hyphens. Script jobs may put them in subfolders; each is exported under its path joined by `__`. Outputs from the latest named run and final checks can accompany a patch. LAI records sizes and SHA-256 hashes and exports successful PNGs under `output_dir/<task-id>/`. Input copies, intermediate files, parameters, logs and outputs persist locally until removed.

## Parameterize ComfyUI

Example for the bundled demo

```json
{"project":"demo","role":"creative","workflow":"diagnostic","goal":"Blue preview","parameters":{"color":255}}
```

For your own reviewed graph add a `parameters` object alongside `graph` and `output`. Use the actual node IDs and field names from your API export.

```json
{
  "seed":{"node":"3","input":"seed","type":"int","min":0,"max":2147483647},
  "denoise":{"node":"3","input":"denoise","type":"float","min":0.3,"max":0.9},
  "prompt":{"node":"6","input":"text","type":"str","max_length":2000},
  "source":{"node":"9","input":"image","type":"image","required":true},
  "style":{"node":"11","input":"lora_name","type":"enum","choices":["style-a.safetensors","style-b.safetensors"]}
}
```

### Capture a graph your own code builds

If your pipeline builds its graph in code and POSTs it to `/prompt`, run it once against the local ComfyUI, then capture that job from ComfyUI's history.

```powershell
# Preview the proposed parameter map for the newest job
.\lai.cmd capture-workflow
# Or a specific job, or a saved /prompt request body
.\lai.cmd capture-workflow --prompt-id <id>
.\lai.cmd capture-workflow --file request.json
# Add it to local.json under the project (local.json is backed up first)
.\lai.cmd capture-workflow --register my_project expression_edit
```

The proposal exposes:
- image-loading nodes as `init`, `mask` or `image` slots, from the node class and title
- the sampler's positive and negative text encoders as `prompt` and `negative`, traced through conditioning combiners
- `seed`, `denoise`, `steps` and `cfg`
- each LoRA loader's model and clip strengths, from -2 to 2

Everything else stays fixed. Registration refuses to overwrite an existing workflow. Review and narrow the ranges, add enums for file choices and set `output` before use.

Only expose safe scalar fields. Use enums for file selections. Input images use mount references. LAI uploads a uniquely named PNG to local ComfyUI, preserving alpha. ComfyUI can retain input copies and prompt history. Omitted optional fields retain their graph defaults. The requesting client supplies parameters explicitly. LAI never clears the shared queue or interrupts another job.

The worker checks the training lock, ComfyUI activity and available VRAM before GPU inference. Auto reserves the GPU whenever ComfyUI responds. Mixed can use spare VRAM when idle. Set a project's `vision_fallback` (for example `"vision"`) to let mixed mode swap a vision task to that smaller model when the requested one would run on CPU but the fallback fits the GPU. The task records `model_fallback` with the requested model and the reason, and retry asks for the requested model again. The fallback must support the task's reasoning effort. `agent_fallback` (for example `"small"`) does the same for text agent tasks. That model is far weaker than the one asked for, so such a task's result carries `quality_warning` ("LOW QUALITY: ran on the small fallback model ..."), its completion-feed headline starts with `[LOW QUALITY: ...]`, and `options().agent_fallback` describes it. `submit(..., fallback=False)` keeps the requested model, and a retry of a task that ran on the agent fallback asks for the requested model with fallback off. A lock blocks workflow dispatch and sends agent inference to CPU. These checks cannot prevent another process from starting after dispatch. Running tasks drain before LAI releases its own GPU model.
