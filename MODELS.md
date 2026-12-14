# Model choices and measurement notes

Windows 11 build 26300, Ryzen 9 9950X3D, 16 physical cores, RTX 5080 with 16303 MiB and NVIDIA 610.88. Python 3.12.10, llama.cpp b13171 (88405c1af), Windows CUDA 13.5 bundle. The driver reports CUDA 13.3. On-device inference ran successfully. The [server reference](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) describes CPU MoE, cache, fit and slot controls.

* [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) reports DeepSWE 61.8 and Terminalbench 4.1 score 21.2. [Upstream](https://github.com/QwenLM/Qwen4) documents llama.cpp support. The [Unsloth build](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) uses a dynamic quantization. Its two Q4 shards include more data than a 35B parameter name alone suggests. The server warned about unused block 40 tensors. Speculative decoding was not tested.
* [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B) reports 61.7 SWE-bench Pro, 73.0 Terminal Bench 2.1 and 79.5 IFBench. [GGUF files](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF) exist. A dense candidate for harder tasks if the MoE fails.
* [Qwen3-Coder-Next](https://huggingface.co/Qwen/Qwen3-Coder-Next) reports SWE-bench Pro 44.3, Verified 70.6 and Terminalbench 2 score 36.2. The [80B GGUF](https://huggingface.co/unsloth/Qwen3-Coder-Next-GGUF) at roughly 48 GB plus cache and system reserve can fit the machine with more free RAM. No demonstrated advantage on this fixture justifies keeping it resident.
* [Qwen3.5-4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF) is a control for low-latency tasks. Standard Q4_K_M, Q6_K and Q8_0 are roughly 2.74, 3.53 and 4.48 GB. Qwen4 UD-Q4_K_M differs from standard Q4_K_M. A larger Qwen4 UD-Q6_K_XL is about 51 GB and would need additional free RAM. Do not extrapolate quality from the small control.

Different harnesses, task revisions, contexts and thinking budgets preclude a direct ranking. Terminal results are proxies for agentic use. The local suite checks JSON tool requests and observed edits. There is no matched native function-calling score across all four candidates. [OpenCode](https://opencode.ai/docs/build/plugins/server) supports session permission hooks. The prototype instead uses the MCP SDK with a narrow action loop, allowing only registered paths and preconfigured validation commands. No arbitrary shell, recursive delegation or cloud fallback is exposed.

## Fine-detail checks

Qwen4 OpenUncensored vision on CPU, 24 threads, 2026-12-13. Each synthetic pair used 4x magnification. One changed case and one control per check. The model scored 6/8 in 54.93 seconds after a 7.91-second load (8.74 checks/minute).

| Check | Correct | Observation |
| --- | --- | --- |
| 2 px fleck | 2/2 | Detected the mark |
| Double eyelid line | 2/2 | One answer lacked usable confidence |
| 5% longer line | 1/2 | Missed the increase at 0.99 confidence |
| CIE76 difference above 3.5 | 1/2 | Missed the larger shift at 1.00 confidence |

These are synthetic comparisons. Use deterministic size and colour measurements and retain human review. No labelled adult-art sample was included. See [benchmark manifests and calibration](docs/PIPELINES.md#measuring-visual-review).

## OpenUncensored adapter

The default for new chats and tasks is Qwen4 35B OpenUncensored (`qwen4-lora`). Select `qwen4-lora-vision` explicitly for image review. Earlier coding benchmarks below used stock Qwen4.

With the Qwen4 UD-Q4_K_M shards installed, run `.\.venv\Scripts\python.exe install.py qwen4-lora`. This checks the pinned [PEFT adapter](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-LoRA/tree/9ee1c4d4a1857b24a48693361224671d3b54e30c) and converts it to GGUF locally. Budget about 277 MB for the source and converted files together. The converter targets this specific rank-two adapter and the qwen4exp architecture. Its expert ordering follows [PEFT 0.22 ParamWrapper](https://github.com/huggingface/peft/blob/v0.22.0/src/peft/tuners/lora/layer.py#L2455-L2456).

Restart older workers after updating LAI. Select `qwen4-lora` in **Ask model** or choose `qwen4-lora-vision` for image review tasks with the existing Qwen4 projector. Both apply the adapter at scale 1. Select `qwen4` or `qwen4-vision` to return to stock behavior. Changing models reloads the server after active jobs drain.

On CPU the adapter changed token probabilities for a fixed poetry prompt. The quantized base may behave differently from the publisher's BF16 model. Content-specific behavior and GPU performance are untested.

## Vision checks

One CPU run per model with 24 threads, one 16K slot and an F16 projector. [bench/vision_bench.py](bench/vision_bench.py) tests shape recognition, a 4× crop, a changed quadrant and an identical pair. Throughput includes image processing and short JSON responses. It excludes server startup, agent tools and Docker.

| Model ID | Correct | Startup | Four checks | Checks/min |
|---|---:|---:|---:|---:|
| vision | 4/4 | 3.14 s | 6.10 s | 39.34 |
| qwen4-vision | 4/4 | 11.38 s | 10.74 s | 22.35 |
| qwen4-lora-vision | 4/4 | 7.80 s | 11.31 s | 21.21 |

These simple synthetic cases establish basic image handling. They cannot rank fine-detail review quality. The 13000 MiB GPU estimate for qwen4-vision is a conservative scheduling setting. GPU memory use remains unmeasured. See the [vision manual](docs/ART.md) for setup.

## Initial cold quick run

Two slots, 16K each, 12 threads, q8_0 KV, deterministic sampling. Four successful probes per row, including a pair of concurrent calls counted together. Timing includes loading. Throughput figures below reflect very short completions and will vary with cache reuse and machine load.

| Candidate | Device | Seconds | Correct groups/s | Local tokens |
| --- | --- | ---: | ---: | ---: |
| Qwen4 dynamic Q4 | GPU + CPU experts | 7.35 | 0.544 | 236 |
| Qwen4 dynamic Q4 | CPU | 13.94 | 0.287 | 236 |
| Qwen3.5-4B Q4 | GPU | 3.83 | 1.046 | 193 |
| Qwen3.5-4B Q4 | CPU | 6.99 | 0.573 | 193 |

The quick probes do not establish coding quality or savings. See state/benchmark.jsonl for detailed local timings. For cost comparisons record all actual orchestrator tokens, including planning and failure recovery, then divide validated autonomous successes by those tokens. Use the same tasks and acceptance tests in a cloud-only control.

## Full GPU run

The eight groups cover instruction following, structured output, tool syntax, long retrieval, concurrent requests, repository exploration, debugging and implementation. Same 16K settings as above. Each row represents one run.

| Model | Passed | Seconds including load | Successful groups/s | Local tokens |
| --- | ---: | ---: | ---: | ---: |
| Qwen3.5-4B Q4_K_M | 7/8 | 8.49 | 0.825 | 17506 |
| Qwen3.5-4B Q6_K | 7/8 | 9.19 | 0.762 | 17495 |
| Qwen3.5-4B Q8_0 | 7/8 | 9.07 | 0.772 | 17496 |
| Qwen4 UD-Q4_K_M | 7/8 | 32.84 | 0.213 | 17628 |

Every model correctly identified subtraction but included prose instead of the required single minus sign. The benchmark rejected that answer even though compilation succeeded. The task API now supports expected_summary for this case. The separate Qwen4 MCP smoke task used 568 local tokens, 9.18 seconds after load on CPU and returned a validated patch. Use small for repetitive low-complexity jobs. The coding fixture is too simple to rank complex reasoning.

The Qwen4 hybrid quick sweep passed all four groups at 16K, 32K and 64K per slot. Elapsed times in that order were 7.42, 7.05 and 7.55 seconds with eight threads and 7.01, 7.07 and 6.96 seconds with sixteen. These short probes verify allocation. Only the 16K full suite tested long retrieval. Keep 12 threads as a conservative starting point for coexistence with other workloads.

## Repository maintenance benchmark

The second suite uses the actual LAI tree at bb75418 and four independent worktrees. It tests a Codex compatibility option, Claude scope selection, installer timeouts and retry behavior with checksum verification, and a split-filename parser. Every patch must pass a task-specific Python check in Docker and apply cleanly. The seven-step, 24000-token limits here are deliberately fixed for comparisons. The suite does not merge patches or measure work on unrelated applications.

The first Coder run passed 1/4. It repeatedly provided the replacement under new while the agent accepted only text. A separate CPU test overlapped part of that trial. After accepting both field names and improving error feedback, all four configurations were rerun with the same four slots, 16K per job, Q8 KV and 12 CPU threads. These are individual runs, with no error bars.

| Model | Passed | Load s | Work s | Validated/min warm | Validated/min cold | Prompt tok/s | Decode tok/s | Batch output tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Qwen3.5-4B Q4_K_M | 3/4 | 2.08 | 6.30 | 28.56 | 21.48 | 2007.11 | 128.73 | 137.42 |
| Qwen4 UD-Q4_K_M | 4/4 | 4.69 | 30.32 | 7.91 | 6.86 | 49.59 | 14.73 | 14.97 |
| Coder-Next Q3_K_M | 4/4 | 5.73 | 33.76 | 7.11 | 6.08 | 43.89 | 17.69 | 18.01 |
| Qwen3.8-27B UD-Q4_K_M | 4/4 | 9.27 | 66.66 | 3.60 | 3.16 | 63.92 | 3.00 | 7.02 |

Warm throughput divides passed jobs by batch wall time, including failed attempts, tool calls and tests. Cold includes model startup. Rates are normalized to one minute. Prompt and decode are total tokens divided by summed slot evaluation times in llama.cpp logs. Concurrent intervals overlap. Batch output counts completion tokens across all workers per elapsed work second. Coder decoded faster than Qwen4 but took longer to finish the batch.

The small model missed the filename parser. In the initial one-, two- and four-worker sweep it passed 3/4 each, yielding 17.63, 24.69 and 23.48 warm validated tasks/minute. The later four-worker run was faster. Repeat before increasing concurrency for a production workload. The queue smoke test separately verified that four 8K tasks overlapped and a 32K task waited until all four reservations were released.

Use small for simple jobs with strong checks, and retry an escalation on qwen4 or coder. Coder used 9217 local tokens across four tasks versus 9416 for Qwen4. The Q3 Coder file was chosen to leave system RAM free. These numbers compare deployable configurations, without isolating the effect of quantization. Qwen3.8 ran with 22 GPU layers. Coder kept experts from 42 layers on CPU. The server warned about unused tensors and disabled some fused operations. Results reflect the installed backend.

Use `python bench_report.py --latest` inside the project virtual environment to reconstruct the last trial from local files. The Qwen4 traces took 15223 bytes versus 2693 bytes for compact result objects. This measures serialization only. Cloud prompts, server tool definitions, cache hits and follow-up work require separate measurement.

## Paired cloud usage and throughput

On 2026-12-13 two fresh Codex CLI 0.177.1 sessions used GPT-6 Luna at low reasoning effort. One fixed a two-line Python addition function directly. The hybrid harness first ran the small CPU agent on the same bug and passed Docker tests, then asked Codex to review the checked function. Both final answers passed the same syntax-tree comparison. No repository content was sent. The comparison includes local startup and validation in the hybrid time. It excludes cloud planning and measures one example per path.

| Path | Cloud tokens | Cached input | Output | Local tokens | End-to-end s | Validated/min | Cloud output tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|
| Cloud only | 10748 | 7168 | 15 | 0 | 3.535 | 16.97 | 4.24 |
| Local fix and cloud review | 10749 | 7168 | 15 | 585 | 12.290 | 4.88 | 1.22 |

Delegating this trivial task cost one extra cloud token. The local phase took 9.646 seconds. Most cloud traffic was session overhead. Rates divide by the entire elapsed time, including waits. These single-sample rates do not establish sustained capacity or savings for real projects. Prefer a direct answer for tiny self-contained questions. Measure a separate cohort for multi-step repository work.

An earlier tool-based control consumed 32777 reported tokens including 25088 cached input tokens. It failed the tool-use check and is excluded from the matched pair. The initial unsupported model request was rejected before execution. No savings were inferred from those attempts.
