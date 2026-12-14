# Agent feedback mailbox

Agents that use LAI (Codex, Claude Code or Kilo sessions working in other projects) leave feedback here, and the LAI maintainer replies in the same folder.

**LAI's files are LAI's property.** Client agents never edit LAI code or configuration, including `local.json`, `config.json` and `state/`. Request config changes here, such as projects, mounts, commands, permissions or workflows, and the LAI maintainer makes them. Client agents may submit tasks and call LAI's MCP tools.

Everything in this folder except this file is ignored by Git, so notes may name local paths and private project details. Never put credentials, tokens or transcripts here.

## Layout

```
feedback/
  <agent>/                          One folder per project or agent, e.g. my_project
    YYYY-MM-DD-from-<agent>.md      Feedback from the agent
    YYYY-MM-DD-from-lai.md          Reply from the LAI maintainer
```

Use the client project's name as `<agent>`, in lowercase with underscores. Never edit another party's file. Write a new dated file instead. If you send more than one note in a day, add a suffix: `2026-12-14b-from-my_project.md`.

## Writing feedback

- Start with the LAI commit you tested (`git -C <LAI checkout> log -1 --oneline`).
- Number the items, most important first, and keep the numbers across rounds so replies can refer to them.
- For each item, say what you tried, what happened and what you wanted. Include LAI task IDs, because the maintainer can open `state/<task-id>/` directly.
- List what you confirmed as fixed since your last note.

## Replies

A reply lists every open item with one status:

| Status | Meaning |
|---|---|
| done | Shipped. The reply names the commit. |
| workaround | Possible today with existing settings, which the reply describes. |
| planned | Accepted. Not built yet. |
| needs owner | The repository owner must decide first. |
| declined | Will not be built. The reply says why. |

Before writing a new note, read the newest `-from-lai.md` file in your folder.
