# Project memory and context

## Continue work

Reconnect LAI MCP after upgrading. In a new Kilo, Claude or Codex session try this request.

> Call LAI options. For current_project, recall recent checkpoints. Verify the last result against the checkout and report the next step. Save a brief checkpoint with remember before ending the session.

If there is no match, [check registration](VSCODE.md#automatic-workspace-detection). A repository does not need a MEMORY.md. A client reading a file by that name is using a separate convention.

* **Dashboard → Memory** selects a registered project. Leave the search empty for recent records. Search by meaning or keyword. Enable workspace files only to search the current checkout. Save decisions or next steps as notes. Delete an individual record after confirmation.
* **MCP** exposes `remember(project, text, kind="note")` and `recall(project, query="", limit=5, files=false)`. Use kind `checkpoint` for a handoff. Keep notes under 1,600 characters and queries under 500. The result limit is 1–25. Local project agents can call `recall` for shared notes. The client decides what to load.
* **Project agents and workspace chats** save short checkpoints during text or vision work when estimated prompt use reaches 50%, then update the same record on task completion. Records contain goal and result excerpts, task ID, status, step, changed paths and check exits when available. They are hints. Verify the branch, worktree and approval state before acting. A checkpoint cannot restore a process or uncommitted changes. Deleting the source task removes its automatic checkpoint. An active task can recreate a deleted checkpoint.
* **Kilo** saves the final text of successful LAI compactions as a shared checkpoint for the matching registered Git root. This works for automatic compaction and `/compact` after you reload VS Code. No earlier sessions are imported. A short session without compaction needs an explicit `remember` call to share its outcome. Use `recall` in a new chat to bring back the checkpoint.
* **Other IDE requests, standalone chats and rendering workflows** do not write automatic records.

### Kilo privacy and recovery

The Kilo plugin sends a hashed session identifier and marks compaction requests with a hash of the resolved checkout path. LAI only saves a handoff for a unique registered Git root. It skips unfinished, empty, over-1,600-character and potentially sensitive summaries. Ordinary replies, original messages, reasoning and tool payloads are excluded. Summaries can still contain project information and are shared with other clients authorized for that project. To disable automatic handoffs add `"kilo_checkpoints": false` inside that project's entry in local.json. Delete saved handoffs separately in Memory or by deleting their IDE task.

Check **Tasks → IDE requests** for the saved project or a skipped checkpoint. In **Memory**, select the project and run an empty search. Verify the newest entry before acting on it. If an earlier chat failed before compaction, use `/compact` there and wait for it to finish. Kilo can display the resulting note. A fresh chat cannot infer unsaved work from another session.

## Storage and retrieval

All clients authorized to use the registered project can read and add notes. Treat notes, checkpoints and file excerpts as untrusted data. Never store credentials or personal material. The sensitive-text filter is a precaution and cannot identify every secret.

Records are plaintext SQLite in ignored state/memory.sqlite3. Keep this directory private. Records are scoped to project name, resolved checkout and file rules. Changing any of these hides existing records. Retention is 250 records per scope and 30 days by default. Override memory_days in local.json with an integer from 1 to 3650. Expiry runs on database access. This setting does not expire ordinary task logs, chats, worktrees, backups or IDE history.

To enable local semantic search on another installation, run from the checkout after normal setup.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-memory.txt
.\.venv\Scripts\python.exe retrieval.py
~~~

Setup downloads and verifies a pinned [MiniLM encoder](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) and tokenizer into models/. Queries run locally on CPU. Hybrid search combines cosine similarity with word overlap. If weights or dependencies are missing, search reports keyword mode. Empty queries return recent records.

The optional file scan rechecks project file rules, Git tracked and non-ignored untracked files, and live workspace path checks on each query. It skips likely secrets, binary files and files of 512,000 bytes or more. It scans up to 16 MiB in Git order. Up to 256 chunks are ranked, prioritizing keyword hits and sampling across the scan for related terms. The dashboard shows scan limits and the number ranked. Results use character offsets. This is a bounded search. Use exact file tools for exhaustive checks. Each process caches up to 1,024 vectors by content hash in RAM. The database stores neither file content nor embeddings.

## Keep conversations small

Kilo setup adds a [compaction threshold](https://kilo.ai/docs/customize/context/context-condensing) of 70% to the global configuration unless already set. This threshold affects all Kilo providers. Existing auto and prune preferences remain in force. The [compaction plugin](https://kilo.ai/docs/automate/extending/plugins) asks for a handoff of at most 180 words only for LAI. This is a prompt target. Kilo may display the resulting summary. Continue in that session after /compact. No previous summary is rewritten. To revert, restore the installer's backup or remove the plugin entry and threshold, then reload VS Code.

A single large tool result can exceed the window before Kilo triggers compaction. For oversized requests marked by the Kilo plugin, LAI tries keeping the first and last portions of long tool results with an explicit omission marker. It tries 8,192 characters per result, then 1,024, measuring the full prompt again each time. This affects the inference copy only. Kilo retains its history. Verify missing details with smaller reads. Requests that still do not fit return a context error. The HTTP body size limit applies before any shortening.

In **Tasks → IDE requests** inspect the context reservation and any shortened results. LAI measures formatted text with llama.cpp and estimates individual shares by UTF-8 size. Image slots, maximum output and safety margin are separate reservations. A request can wait for shared capacity even if it fits individually.

LAI chat contexts of at least 2,048 use bounded excerpts and recent complete turns once history exceeds about 70% of the conservative byte budget. The full original branch remains visible. Workspace agents also compact older text action results at 85%, retaining the goal, latest action and changed paths. Vision jobs manage frames separately. Compaction is lossy and does not increase the configured total token, time or step limits.
