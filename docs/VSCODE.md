# VS Code and Kilo Code

Use **LAI / Qwen4 35B OpenUncensored** as Kilo's main coding model. Kilo owns the conversation and the editor. The LAI provider schedules model calls, and LAI MCP exposes local project agents. You can use either connection independently.

| Connection | Address | Responsibility |
| --- | --- | --- |
| [Kilo custom provider](https://kilo.ai/docs/code-with-ai/agents/custom-models) | http://127.0.0.1:18742/v1 | Chat Completions, streaming, native function calls |
| [Kilo MCP](https://kilo.ai/docs/automate/mcp/using-in-kilo-code) | LAI venv running lai.py mcp over stdio | Project discovery, delegation, task results and cancellation |
| [Dashboard](http://127.0.0.1:18741/) | http://127.0.0.1:18741 | Requests, resources, approvals and artifacts |

## First use

1. Install the [Kilo Code VS Code extension](https://marketplace.visualstudio.com/items?itemName=kilocode.kilo-code) and complete [LAI setup](../README.md#setup). The default profile needs both Qwen4 weight shards and the converted adapter.
2. Run the following in PowerShell from the LAI checkout. The first command previews the changes. The second applies them globally to this user's Kilo configuration.

~~~powershell
$p = ".\.venv\Scripts\python.exe"
& $p kilo.py --dry-run
& $p kilo.py
~~~

3. Start the dashboard with `.\lai.cmd dashboard`. A connected LAI MCP process can also start the worker. After first setup, if an older worker was running, let its queue drain, stop the dashboard and close the clients holding it open. Restart the dashboard and clients. A manually started worker needs a restart too.
4. In VS Code run **Developer → Reload Window** from the Command Palette. Select **LAI → Qwen4 35B OpenUncensored** in a new Kilo chat if the extension remembers another selection. Check that the **lai** MCP server is enabled. Project-specific Kilo settings can override the global model.
5. Refresh the dashboard and check **Overview → IDE gateway**. Under **Tasks → IDE requests** a row represents one HTTP completion. A single Kilo turn can make several calls. Search by the short session tag to group related requests. LAI hashes an incoming session ID or user tag and falls back to the first user message. The fallback can group identical prompts or change when Kilo compacts history.

## Automatic workspace detection

After updating LAI, reconnect the **lai** MCP server or reload the VS Code window. Ask Kilo to call `lai_options` and report `current_project`. For a registered checkout, Kilo can use that name when delegating. This runs on MCP discovery, independently of the model provider. A plain chat completion does not call MCP automatically.

LAI checks the folder reported by the MCP client on each discovery call. When the client does not advertise workspace roots, LAI uses the directory where the client started the MCP process. Reconnect after switching folders in that case. LAI walks up to the nearest Git root and compares its resolved path with the registered paths. A subfolder matches its repo. A nested repository, another clone or a linked worktree has its own root. Folder names alone never select a project.

### First opening an existing project

* If the checkout is already registered, the first call returns its configured name even in a brand-new chat.
* If `workspace.status` is `unregistered`, Kilo can still work using its own editor permissions. To enable local delegation, [register the existing checkout](../README.md#register-a-project) in LAI's ignored `local.json` with its file rules, editable paths and checks. Call `lai_options` again. You can reuse the existing Git history. Opening the folder creates no files or permissions in the repo.
* If `current_project` is null, check the status. Open one local Git folder for `multiple_roots`, `no_git_root` or `unavailable`. For `ambiguous`, choose the appropriate registered alias explicitly. Never assume the first listed project is the current one.

## Delegate work

Try this in a fresh Kilo chat with a registered project. The demo needs to have been initialized by the LAI setup or smoke test.

> Use the lai MCP server. Call options first. Submit a read_only reviewer on demo to explain the bug in calc.py. Poll result with a short wait. Summarize the evidence without changing files. If approval is pending, tell me which action needs review.

For your own project replace demo with the registered project name. Use parallel for independent jobs. On a four-slot worker start with three delegates using the same model as the main agent. LAI does not automatically spawn agents for every question. Kilo's own subtasks are distinct from LAI MCP submissions. For repeatable behavior put the delegation instruction in your project's agent instructions.

Kilo can use its native editor and shell tools on the open VS Code workspace. [Kilo permissions](https://kilo.ai/docs/customize/agent-permissions) govern these actions. LAI's gateway returns tool calls to the requesting client and never executes them. LAI's separate [workspace and approval rules](TOOLS.md) govern registered project jobs submitted to MCP. For isolated patches, choose worktree. For uncommitted changes, choose read_only or workspace_write. Review pending requests in **Tools**. No MCP operation can grant a dashboard approval.

## Reply and summary language

The Kilo plugin asks LAI models to reply in English unless the user explicitly requests another language. Compaction handoffs always request English prose, preserving filenames and identifiers. These instructions apply to future requests after reloading the VS Code window. They do not translate existing messages or checkpoints.

## Reduce repeated shell approvals

The LAI Kilo plugin asks the model to use **Read** for files and directory listings, **Glob** to find paths, and **Grep** to search contents. It encourages short reads to save context. Reload the VS Code window after updating the plugin. The next request in an existing chat gets the guidance.

This is model guidance. Kilo still enforces the active permission rules. A **Shell** request for Get-Content, Get-ChildItem or Select-String can require approval even for a workspace file. If that happens, ask the agent to use the native tools for ordinary inspection. Keep separate approval checks for commands, edits and external paths. Never use another tool to bypass a denied operation.

## What the installer changes

The installer adds a global 70% compaction threshold when unset and a short handoff prompt for LAI sessions. Reload VS Code after installation. See [memory and context](MEMORY.md) for recovery, limits and rollback. Kilo may display a successful `/compact` summary directly in the chat.

* The script updates the existing user configuration at ~/.config/kilo/kilo.jsonc or kilo.json, creating kilo.jsonc when needed. It saves a sibling backup before rewriting. Other provider and MCP entries are preserved. Rewriting normalizes JSON and removes comments. The backup keeps the original formatting.
* It sets the primary model to lai/ followed by the current LAI default. It registers installed profiles, reasoning choices, supported input types and their current context limits. The output cap is the smaller of 8192 tokens and one quarter of the context window. Re-run setup with --replace after installing an image projector or changing the available models.
* It adds permission prompts for shell, edits and external directories when no permission policy is already present. Review your actual Kilo permissions and any workspace overrides. The installer leaves existing policies intact.
* It creates a random persistent bearer token in ignored state/provider.key. The global provider uses Kilo's trusted file reference. Keep this file and local backups private. The llama.cpp key is separate and ephemeral. Never commit either token.
* The generated configuration contains absolute paths to this checkout and its venv so Kilo can work from other folders. After moving the checkout, adding models, changing context limits or changing the port, run the command below and reload VS Code. Review any existing LAI entries before replacing them.

~~~powershell
.\.venv\Scripts\python.exe kilo.py --replace
~~~

## Images and reasoning

Kilo shows reasoning and attachment capabilities for supported models. With the Qwen4 projector installed, use the same lai/qwen4-lora selection for text and images. A request containing an image uses qwen4-lora-vision automatically. A text-only request uses the lighter text profile. You can also select the explicit vision profile to keep it loaded across text turns. Changing profiles can require a model reload. The dashboard shows the actual loaded profile.

Use Kilo's variant picker to choose reasoning effort. Qwen4 supports off, low, high and xhigh. The reasoning capability flag means the model supports this choice. Without an explicit effort LAI uses off. Increasing effort consumes some of the output budget. Working with images means analysis and text responses. The gateway does not generate images.

For manual configuration, Kilo uses `reasoningEffort` in the variant. The HTTP API uses `reasoning_effort`. After changing the global file, reload VS Code and start a fresh chat. If an attachment is missing, check that Kilo has permission to read that file. Check the actual model and effort on the dashboard under **Tasks → IDE requests**.

An API client can send a user content array with a text part and an image_url part. For example, replace the placeholder with actual base64 bytes.

~~~json
{
  "model": "qwen4-lora",
  "reasoning_effort": "low",
  "messages": [{"role":"user","content":[
    {"type":"text","text":"Describe the chart."},
    {"type":"image_url","image_url":{"url":"data:image/png;base64,BASE64_BYTES"}}
  ]}]
}
~~~

Use inline static PNG, JPEG or WebP data. Up to six images per request including history, 8 megapixels and 8192 pixels per side per image. The complete JSON body must fit in 8 MiB including base64 overhead. URLs and local file paths are rejected. The worker reserves up to 2048 extra context tokens per image. Crop large images before attaching them.

## Scheduling and retention

The same worker and llama.cpp process serve the IDE and project agents. Requests using the same weights and device can overlap within slot and token limits. While the main model is generating it uses one slot. A tool call releases the slot while Kilo runs tools or waits for MCP. Each follow-up is a new request. IDE priority is 11, above the -10 to 10 range for project tasks. There is no preemption of an active request. After a normal reply the worker briefly holds the last slot for a follow-up when multiple slots are available. Adjust interactive_hold_seconds in local.json (default 15, zero disables the hold).

The worker counts the formatted prompt, including tools, using llama.cpp and reserves space for the output and a small margin. With a 65,536-token pool, large IDE requests can temporarily reduce concurrency. Context full means you should compact the session, disable unused tools or reduce output length. Switching models or devices waits for active inference to drain. ComfyUI scheduling applies as usual.

During streamed requests, the dashboard shows processed prompt tokens and then generation speed. The gateway forwards SSE comments as keepalives while reading the prompt. Non-streamed calls report final usage when complete. The last completed speeds and five-minute averages are separate from live speeds.

LAI keeps provider request bodies and response chunks in memory. The queue retains metadata including model, session tag, timings, token counts, status and finish reason. Provider rows have no trace or saved reply. The plugin marks Kilo compactions so LAI can save a short completed handoff in shared project memory. See [Kilo privacy and recovery](MEMORY.md#kilo-privacy-and-recovery) for exclusions, opt-out and deletion. Oversized Kilo requests can use marked tool excerpts. Resend failed requests from Kilo. The IDE, model server diagnostics and delegated MCP tasks have their own storage and logs. Treat those as private. Selecting a local model routes those completions locally. Other Kilo services and separately enabled tools may still use the network.

## API and verification

The worker serves IPv4 loopback only. It starts the gateway when state/provider.key exists. Use an Authorization bearer header. The API accepts JSON requests with Content-Length up to 8 MiB. Browser-origin requests are rejected. Supported routes are GET /v1/models and POST /v1/chat/completions. This is a subset of the OpenAI API for chat with text and optional image inputs. It supports non-streaming JSON, SSE, a single completion, function tools and tool replies, sampling settings, response_format and model-specific reasoning_effort. The default effort is off. The Responses API, embeddings and remote image URLs are unsupported. Native tool use depends on the selected model and template.

~~~powershell
$base = 'http://127.0.0.1:18742/v1'
$headers = @{ Authorization = 'Bearer ' + (Get-Content -Raw state/provider.key).Trim() }
Invoke-RestMethod "$base/models" -Headers $headers
$body = @{
  model = 'qwen4-lora'
  messages = @(@{role='user'; content='Reply with the word ready.'})
  max_tokens = 32
} | ConvertTo-Json -Depth 6
Invoke-RestMethod "$base/chat/completions" -Method Post -Headers $headers -ContentType 'application/json' -Body $body
~~~

| Symptom | Check |
| --- | --- |
| Offline gateway | Check the worker and key file. If port 18742 is busy, set provider_port in ignored local.json, restart the worker and rerun setup with --replace. |
| 401 | Ensure the trusted global config resolves the key file, then reload VS Code. Avoid putting the secret in a workspace config. |
| 400 | Check model ID, tool messages, context and output size. |
| 429 or waiting | Check running agents, pending approvals and context reservations. The running model can take time to load. |
| No delegate tasks | Confirm the lai MCP connection and explicitly request lai submit or parallel. |
| IDE runs disconnected | Restart the client after editing configuration. Check that the model picker shows the LAI provider. |

To disable just the gateway set provider_port to 0 and restart the worker. To rotate the token, stop the worker, move the old key to a protected location, rerun setup, then restart both processes. To remove the integration, restore the saved config backup or remove only the LAI provider and MCP entries and choose a different default in Kilo. Keep unrelated configuration changes made since the backup.
