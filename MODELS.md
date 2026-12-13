# Model choices and measurement notes

Windows 11 build 26300, Ryzen 9 9950X3D, 16 physical cores, RTX 5080 with 16303 MiB and NVIDIA 610.88. Python 3.12.10, llama.cpp b13171 (88405c1af), Windows CUDA 13.5 bundle. The driver reports CUDA 13.3. On-device inference ran successfully. The [server reference](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) describes CPU MoE, cache, fit and slot controls.

* [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) reports DeepSWE 61.8 and Terminalbench 4.1 score 21.2. [Upstream](https://github.com/QwenLM/Qwen4) documents llama.cpp support. The [Unsloth build](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) uses a dynamic quantization. Its two Q4 shards include more data than a 35B parameter name alone suggests. The server warned about unused block 40 tensors. No speculation or vision was tested.
* [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B) reports 61.7 SWE-bench Pro, 73.0 Terminal Bench 2.1 and 79.5 IFBench. [GGUF files](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF) exist. A dense candidate for harder tasks if the MoE fails.
* [Qwen3-Coder-Next](https://huggingface.co/Qwen/Qwen3-Coder-Next) reports SWE-bench Pro 44.3, Verified 70.6 and Terminalbench 2 score 36.2. The [80B GGUF](https://huggingface.co/unsloth/Qwen3-Coder-Next-GGUF) at roughly 48 GB plus cache and system reserve can fit the machine with more free RAM. No demonstrated advantage on this fixture justifies keeping it resident.
* [Qwen3.5-4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF) is a control for low-latency tasks. Standard Q4_K_M, Q6_K and Q8_0 are roughly 2.74, 3.53 and 4.48 GB. Qwen4 UD-Q4_K_M differs from standard Q4_K_M. A larger Qwen4 UD-Q6_K_XL is about 51 GB and would need additional free RAM. Do not extrapolate quality from the small control.

Different harnesses, task revisions, contexts and thinking budgets preclude a direct ranking. Terminal results are proxies for agentic use. The local suite checks JSON tool requests and observed edits. There is no matched native function-calling score across all four candidates. [OpenCode](https://opencode.ai/docs/build/plugins/server) supports session permission hooks. The prototype instead uses the MCP SDK with a narrow action loop, allowing only registered paths and preconfigured validation commands. No arbitrary shell, recursive delegation or cloud fallback is exposed.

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

Every model correctly identified subtraction but included prose instead of the required single minus sign. The benchmark rejected that answer even though compilation succeeded. The task API now supports expected_summary for this case. The separate Qwen4 MCP smoke task used 568 local tokens, 9.18 seconds after load on CPU and returned a validated patch. Use small for repetitive low-complexity jobs. Keep qwen4 as the default general candidate pending representative repository tests. The coding fixture is too simple to rank complex reasoning.

The Qwen4 hybrid quick sweep passed all four groups at 16K, 32K and 64K per slot. Elapsed times in that order were 7.42, 7.05 and 7.55 seconds with eight threads and 7.01, 7.07 and 6.96 seconds with sixteen. These short probes verify allocation. Only the 16K full suite tested long retrieval. Keep 12 threads as a conservative starting point for coexistence with other workloads.
