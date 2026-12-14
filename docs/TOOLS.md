# Tools and approvals

Open [Tools](http://127.0.0.1:18741/#permissions) on the machine running LAI. Adjust the port if you changed it. Update dependencies with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` after pulling changes. Restart the dashboard, worker and any existing MCP clients after a software update. Refresh the browser.

## Try it

1. Open **Ask model → Tools for this chat**, select **python** and ask “Use Python to calculate the sum of squares from 1 through 100.”
2. Open the review banner. Check the task, image, command and source. **Allow once** permits that request. **Deny** stops the task. Closing the dialog leaves it pending.
3. Return to the chat for the answer. Open task details to see the review history. Selected tools carry over to follow-ups. Every new call requires a fresh decision.

Chat starts without project files. Use **New task** with a registered project and the developer role to change code. **Additional tools** is optional. For example, an MCP client can call `submit(project="demo", role="developer", goal="Fix addition and run the tests", tools=["python"])`. Check `options().project_tools` first. Workflows cannot request extra tools.

The dashboard can review several concurrent jobs. Each pending request holds an agent slot. It expires after the project's `permissions.approval_minutes` (default 5, at most 1440). Waiting for a decision does not count against the task's execution timeout. The task records it as `paused_seconds`, and the timeout clock resumes after the decision. Denial and expiry escalate the job. Cancellation stops it cooperatively. Retrying creates fresh requests. MCP clients can see the pending kind and expiry in `result` and cannot decide through LAI's MCP API.

## Workspaces

Open **Ask model → Workspace** in a new chat. Choose a registered project or keep **No workspace** for ordinary chat. Workspace and access stay fixed across turns, retries and branches. Start a new chat to change them. **New task** offers the same modes for project agents.

| Access | MCP mode | Behavior |
| --- | --- | --- |
| Read-only | `read_only` | Read a fresh snapshot of saved files each turn. No writes to the project. Default for workspace chats. |
| Workspace write | `workspace_write` | Edit a private snapshot, run checks, then review the proposed files under **Tools**. Allow once writes to the checkout without staging or committing. |
| Isolated worktree | `worktree` | Start at committed HEAD. Each chat follow-up reapplies its parent's cumulative patch on the original base. Download the patch from **Details**. Default for tasks. |

Live modes include tracked changes and non-ignored untracked files saved to disk. Files must match the project's `files` patterns. Live edits also require `editable` and a role that edits (developer). Workspace chats use the reviewer role for read-only access and developer for edits. LAI skips links, suspected credentials, non-UTF-8 data and files of 512,000 bytes or more. The live snapshot budget is 64 MiB. Keep file patterns narrow. Saved logs and validation copies can include private source text. Registered read-only input mounts remain available.

Live modes disable host Python and custom MCP extensions. Optional web calls still require review. Approving Docker validation never grants a live write. A final live edit always needs its own approval, even with automatic isolated edits enabled. LAI rechecks destination contents before writing and stops on a conflict. Avoid concurrent edits during application. Replacement is per file, so an OS error partway through a batch can leave some files updated. Check the task's modified paths. Deleting a chat does not revert edits.

### MCP examples

Use `options()` to list registered projects and `workspace_modes`. Pass project names instead of arbitrary paths.

```python
chat(project="demo", goal="Read calc.py and explain the current bug.")
result(task_id="<first turn ID>", wait_seconds=30)
chat(project="demo", parent_id="<first turn ID>", goal="Which test catches it?")
submit(project="demo", role="developer", mode="workspace_write",
       goal="Fix addition and run the tests.")
```

Only MCP-started chats return their answer through `result`. Dashboard chat answers stay out of that response. Each `parallel` job can specify its own mode. Restart an existing MCP client to discover the new schema.

## What runs where

| Tool or action | Access |
| --- | --- |
| Project edit | Isolated edits produce a patch. Live edits require a final review of the before and after contents. |
| Project Docker check | Runs the displayed command list with a copy of allowed files and any approved input mounts. Covers named commands and validation on finish. |
| python | Runs a snippet in offline Docker with a clean scratch directory. The default local image is `python:3.12-alpine`. No project mount. |
| web_search | Sends the displayed query to DuckDuckGo. Results may be empty when the provider throttles or challenges the request. |
| fetch_page | Reads a public HTTPS page as text. No interactive browser or signed-in cookies. The web server rejects private destinations by default. |
| host_python | Disabled by default. Runs the exact source with the checkout's Python under your Windows account. It can read or change files and use the network. The working directory and isolated Python imports do **not** sandbox it. |
| mcp_NAME | Starts a trusted local server and calls one configured tool. The server itself has your account's privileges. |

Generated Python has a 30-second execution budget. Tool results sent back to the model are clipped to 3,200 characters. The default is six optional calls per task or chat turn. The model may finish without using a selected tool. Check its review history before relying on claims of execution.

## Configure access

Merge just the overrides you need into ignored `local.json`. This example restricts the demo agent to offline Python and one initial page hostname, with manual edits and validation. The domain setting only affects the initial fetch URL. It does not constrain search, redirects or other servers.

```json
{
  "tools": {
    "web": true,
    "domains": ["docs.python.org"],
    "host_python": false,
    "max_calls": 6
  },
  "projects": {
    "demo": {
      "tools": ["python", "fetch_page"],
      "permissions": {"edit": "ask", "docker": "ask"}
    }
  }
}
```

Set `tools.web` to false to remove both web actions. An empty project tools list removes all optional tools. The project default includes available Python-in-Docker and web tools. Host Python requires `tools.host_python` set to true. Projects also need `host_python` in their tools list. Review any script as if you were about to run it yourself. A script can start other processes that outlive the timeout.

Project permissions accept `ask`, `deny` or `allow` for **edit** and **docker** separately. Reserve automatic permission for trusted, unattended fixtures. Docker permission includes execution of edited project code through configured checks. These settings never preapprove optional tools. Existing Git operations, allowed reads and registered ComfyUI workflows retain their existing trust model.

## Reuse an MCP tool

LAI serves Codex and Claude through MCP. Its worker uses the [Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk) as a client of the [DuckDuckGo server](https://pypi.org/project/duckduckgo-mcp-server/) and any additional stdio servers you register. Each call opens a fresh session. The queue and approval decisions belong to LAI.

For a trusted server you already installed, adapt this example in `local.json`. Command paths resolve from the checkout. The alias below appears as `mcp_lookup` in chats. Add that name to a project's tools list to offer it there too.

```json
{
  "tools": {
    "mcp": {
      "lookup": {
        "command": [".venv/Scripts/python.exe", "my_server.py"],
        "tool": "lookup",
        "description": "Look up a public reference. Supply arguments with a string field named title."
      }
    }
  }
}
```

The model supplies only the arguments object. Check the command and arguments before approval. Keep credentials out of commands and prompts. Treat tool output, web pages and repository text as untrusted. Reject requests to transmit private data or run unexplained code.

Keep LAI on a trusted local machine. Local programs may access the dashboard and task files. The dashboard token and origin checks protect browser requests, and do not authenticate individual OS users. Pending details, traces and worktrees can contain sensitive data. The review history records the kind, outcome, timestamp and digest after each decision.
