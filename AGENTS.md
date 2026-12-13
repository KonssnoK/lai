# Repository workflow

Commit completed changes locally after validation. Leave pushes and remote publication to the repository owner unless they explicitly request a push for the current change.

Use the checkout's .venv for Python commands. Resolve resources relative to the checkout and keep machine-specific paths in ignored local configuration. Exclude models, runtime binaries, credentials, worktrees and task data from commits.
