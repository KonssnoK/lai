# Working with LAI on GitHub

[Home](../README.md) · [Running agents](AGENTS.md) · [Repository](https://github.com/KonssnoK/lai)

Use this guide to install from GitHub, update an existing checkout, review agent work and contribute a change. Commands use PowerShell. The LAI repository holds the platform. Each project you delegate has its own Git history and remote.

## Get the code

For a new installation, open PowerShell in a directory where you want the checkout.

```powershell
git clone https://github.com/KonssnoK/lai.git
Set-Location lai
git remote -v
git status -sb
```

Continue with [setup](../README.md#setup). The clone contains source and configuration. It excludes model files, Python environments, runtime binaries and local task records.

For an existing installation, close active MCP clients after tasks finish and check the working tree. Save any local edits before updating.

```powershell
# Start in your existing LAI checkout.
git status -sb
git fetch origin
git log --oneline HEAD..origin/main
git diff --stat HEAD origin/main
git switch main
git pull --ff-only origin main
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v
```

Review new settings against local.json. Restart your MCP client. If Git refuses the fast-forward, inspect the diverging commits with `git log --oneline --left-right main...origin/main` before reconciling the branches.

## Contribute a platform change

Start from an updated main branch. This example changes documentation.

```powershell
git switch -c docs/agent-examples
# Edit the intended files.
git diff -- README.md docs
git add -- README.md docs/AGENTS.md
git diff --cached --check
git diff --cached
.\.venv\Scripts\python.exe -m unittest -v
git commit -m "Document agent examples"
git push -u origin docs/agent-examples
```

Open [a pull request](https://github.com/KonssnoK/lai/compare) targeting main. Include the goal, files changed, checks run, known limitations and any measured performance changes. For runtime changes include the model, quantization, context, slots, device and thread count. See [GitHub's pull request instructions](https://docs.github.com/en/pull-requests/how-tos/create-pull-requests/creating-a-pull-request).

## Review a local agent patch

Use the project repository that was registered with LAI. Replace the three example values. Check that the checkout is clean and its HEAD matches the task's base before applying anything.

```powershell
# Start in the LAI root. This example uses a sibling project.
$project = (Resolve-Path ../math).Path
$task = 'replace-with-task-id'
$branch = 'fix/validated-addition'
$patch = Join-Path $PWD "state\$task\change.patch"
Set-Location $project
git status --short --branch
git rev-parse HEAD
git remote -v
Get-Content -LiteralPath $patch
git apply --stat $patch
git apply --check $patch
```

Proceed only after reviewing the diff, confirming the intended destination and resolving any mismatch. The following commands modify the checkout. Run the project's documented tests before committing.

```powershell
git switch -c $branch
git apply --index $patch
git diff --cached --check
git diff --cached
# Run project-specific checks here.
git commit -m "Fix addition and verify the result"
git push -u origin $branch
```

If several agents touched the same files, apply one reviewed patch at a time. Recheck the next patch against the updated checkout. A conflict calls for review or a new task based on the updated commit. LAI never pushes worktree changes automatically.

## Verify publication

After a push, compare the local and remote hashes for the branch you published.

```powershell
$branch = git branch --show-current
git rev-parse HEAD
git ls-remote origin "refs/heads/$branch"
git status -sb
```

Matching hashes confirm the remote branch points to your commit. A local commit alone does not publish changes.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Authentication cancelled or failed | Run Git from an interactive terminal and complete Git Credential Manager sign-in. See [Windows credential setup](https://docs.github.com/en/get-started/git-basics/caching-your-github-credentials-in-git?platform=windows). |
| Repository missing or access denied | Check the URL with git remote -v and confirm your GitHub account has access. |
| Push rejected because the remote advanced | Fetch and inspect the new commits. Integrate changes on a branch and rerun checks. Avoid force-pushing shared main. |
| Model files or logs appear staged | Stop before committing. Inspect git diff --cached --stat and unstage specific paths with git restore --staged -- PATH. |
| Reporting a bug | Share a minimal reproduction, versions and sanitized errors. Omit local.json, prompts, access tokens, private source, task traces and full environment dumps. |
