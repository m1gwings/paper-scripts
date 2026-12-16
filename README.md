# paper-scripts

Use `paper` to write LaTeX papers, posters, and slides locally or with a cloud coding agent.

- **`paper commit`** creates a local checkpoint.
- **`paper backup`** pushes committed work to your private GitHub repository only.
- **`paper publish`** reconciles both remotes, backs up the integrated commit on GitHub and exports its manuscript to Overleaf. Review and build the manuscript before publishing.

```mermaid
flowchart LR
    U[Author or coding agent] -->|paper commands| P[paper CLI]
    P -->|backup & feature branches| G[Private GitHub repo]
    P -->|local publish| O[Overleaf]
    P -->|cloud sync or publish| A[Trusted GitHub Actions]
    A -->|reconcile & publish| O
    G --> V[Unprivileged PDF preview]
    V --> R[Private PDF artifact]
    R --> N[Trusted notification workflow]
    N --> D[Discord / webhook / Pushover]
```

## Installation

On Linux or macOS with `workspace-release` from the agents configuration, install the committed checkout with these commands.

```bash
git clone https://github.com/m1gwings/paper-scripts.git ~/Projects/paper-scripts
workspace-release publish ~/Projects/paper-scripts
```

Publishing tests the committed tree and switches the four commands in [`release.toml`](release.toml) to an immutable release. Put `~/.local/bin` on your `PATH` for `paper`, `project-open`, `project-terminal` and `workspace-edit`. Publish again after committing changes.

For standalone use, run `export PATH="$PWD:$PATH"` from the tool clone before changing directories. Check with `paper help`. In an initialized paper, `.paper/runtime/paper help` uses that project's pinned copy.

| Operation | Requirements |
| --- | --- |
| Run `paper` | Bash, Git, `readlink -f` and Python 3.9+ |
| Publish the tools or run the test suite | Python 3.11+ |
| Create repositories, configure CI or dispatch cloud workflows | GitHub CLI (`gh`) |
| Build locally | `latexmk` and TeX. Projects with `.paper/tex_environment.json` require the pinned toolchain for the host. |
| Open a workspace | VS Code (`code`) for `--vscode`, Kitty and Micro for `--terminal` |
| Restore native Overleaf TeX | Linux `x86_64`, Python 3.12+, Perl, `curl`, `tar` and `xz` |
| Compare rendered pages | Poppler’s `pdftoppm` |

## Quickstart

Sign in with `gh auth login`. Create a **Blank Project** on Overleaf. Use its ID or full `https://www.overleaf.com/project/ID` URL in the command for your document type.

```bash
paper create OVERLEAF_ID OWNER/my-paper             # default directory: ./paper
paper create --poster OVERLEAF_ID OWNER/my-poster   # default directory: ./poster
paper create --slides OVERLEAF_ID OWNER/my-slides   # default directory: ./slides
```

Use username `git` and a Git token from your Overleaf account settings. The token is separate from your website or SSO password. `paper create` clones Overleaf, initializes the project, commits locally and pushes to a new **private** GitHub repository. Run the remaining commands inside the new project (`cd paper`, `cd poster` or `cd slides`). The starter reaches Overleaf when you run `paper publish`.

## Everyday workflows

Use the collaborative **base branch** (usually `main` or `master`) for direct edits. Local commands detect it from Overleaf’s tracking references. Cloud commands use `base_branch` in `.paper/config.json`.

**Small direct edit**

```bash
paper sync
paper open
# edit and review locally
paper commit "Clarify the stopping-time argument"
paper publish
```

**Isolated feature branch**

```bash
paper start new-lower-bound
# edit and build
paper commit "Add the first lower-bound construction"
paper backup
# iterate until ready
paper publish
```

`paper start` syncs the base before branching and backs up the new branch immediately. After [publication](#reconciliation-rules), you’re on the updated base. The feature branch stays available for review and cleanup.

**Cleaning up merged feature branches**

```bash
paper clear-feature-branches               # list eligibility without deleting
paper clear-feature-branches --all-merged  # delete branches merged into local & GitHub bases
```

**Standalone research notes**

```bash
paper note new lower_bound --title "Lower Bound Derivation"
paper build notes/lower_bound.tex
paper note list
```

**Resolving a conflict during `paper sync` or `paper publish`**

```bash
git status
# edit conflicted files
git add <resolved-files>
git merge --continue
paper status
```

If the conflict interrupted a feature publication, switch back to that feature branch before retrying `paper publish`. A retry on the base publishes only the base. To abandon a merge in progress, run `git merge --abort`.

## Command reference

Run `paper help` for the complete reference and `paper examples` for compact recipes.

At a terminal, `paper` shows step durations, follows cloud CI runs live and reports LaTeX errors as `file:line`. Failed Git steps include diagnostics and a suggested command. Agents and pipes get plain output. Set `WORKSPACE_UI=plain|human` to choose a view.

### Lifecycle & remotes

| Command | Description |
| --- | --- |
| `paper create [--poster \| --slides] [--force] OVERLEAF_ID OWNER/REPO [DIR]` | Clone an Overleaf project, initialize infrastructure, and create its private GitHub mirror. |
| `paper init [--poster \| --slides] [--force \| --workflow-only]` | Initialize or conservatively upgrade infrastructure inside an existing Git repository. |
| `paper gitignore` | Create the standard paper `.gitignore` if none exists (never overwrites an existing one). |
| `paper sync` | Reconcile GitHub and Overleaf into the local base branch. |
| `paper start NAME` | Sync the base branch, create feature branch `NAME`, and back it up to GitHub. |
| `paper commit "MESSAGE"` | Stage all changes and create a local commit (pushes nowhere). |
| `paper backup` | Push the current committed branch to GitHub without touching Overleaf. |
| `paper publish` | Reconcile remotes, integrate committed work, back up to GitHub, and publish to Overleaf. |
| `paper abort` | Confirm and delete the current feature branch locally and on GitHub. |
| `paper clear-feature-branches [NAME ... \| --all-merged] [--yes] [--dry-run]` | Inspect or safely delete feature branches merged into both local and GitHub bases. |
| `paper status [--verbose]` / `paper doctor` | Inspect manuscript sync state, GitHub backup state, configuration, and required tools. |

### Building, viewing, notes & workspaces

| Command | Description |
| --- | --- |
| `paper build [--watch] [ROOT.tex]` | Compile into `output/` once or on saved changes. |
| `paper watch register \| unregister \| status \| stop` | Manage the [shared build watcher](#watching-saved-changes). |
| `paper view [ROOT.tex]` | Build and open the PDF. |
| `paper clean [ROOT.tex]` | Remove generated build files for the selected document. |
| `paper note new NAME [--title TITLE] [--open] [--force]` | Create a standalone LaTeX note in `notes/<name>.tex` using the project's macros. |
| `paper note list` | List research notes with their titles and build status. |
| `paper tex sync \| enroll \| capture \| install \| status \| check \| compare-pdf` | Capture, restore and verify a [pinned Overleaf TeX Live environment](docs/tex_environment.md). |
| `paper open [DIR \| ALIAS] [--terminal \| --vscode]` | Open a paper workspace (see [Local workspaces](#local-workspaces) for `project-open`, `project-terminal`, and `workspace-edit`). |

### Tasks, CI & notifications

| Command | Description |
| --- | --- |
| `paper task status [--all]` / `paper task delete ID ...` | List open/completed task records or move selected tasks (by number or folder name) to `tasks/.trash/`. |
| `paper configure-ci [--environments-only]` | Create protected GitHub Actions environments and store the Overleaf token. |
| `paper configure-notifications [--provider PROVIDER] [--device NAME] [OWNER/REPO ...]` | Configure notification credentials (`discord`, `pushover`, or `webhook`) for one or more repositories. |
| `paper notify --title TITLE --message MESSAGE [--url HTTPS_URL]` | Dispatch a notification through the trusted GitHub Actions workflow. |
| `paper notify-test` | Send a test notification using the configured provider. |

## Project layout, scaffolding, and upgrades

### Repository layout

The generated project files travel with the repository.

```text
AGENTS.md                              project-specific instructions and managed workflow blocks
.paper/config.json                     non-secret project settings
.paper/manifest.json                   managed-file versions and hashes
.paper/WORKFLOW.md                     concise lifecycle contract
.paper/runtime/                        pinned paper-scripts runtime for CI and standalone use
.github/workflows/paper-preview.yml    unprivileged PDF preview build
.github/workflows/paper-notify.yml     trusted notification workflow
.github/workflows/paper-publish.yml    trusted sync and publication workflow
notes/                                 standalone research notes
tasks/                                 task records (NNN_slug/task.md) and task artifacts, created on demand
```

The installed `paper` command uses the published release. CI uses the runtime committed in the paper. To update that copy, run the installed `paper init`, review the diff and commit it.

The first `workspace checkpoint` creates `tasks/NNN_slug/task.md`. Its generated block holds the title, status, ID, objective, current checkpoint and next step. Put notes below the block and artifacts beside the record. Commit them together so `workspace resume` can import the task on another machine. Without `workspace` you can write the same record by hand. Use `paper task delete` with a number such as `002` or a folder name. `paper init` retires `tasks/index.md` and `tasks/template.md` when Git holds them unmodified.

### Scaffolding and upgrades

`paper init` inspects the repository before writing files.

- **Blank projects** receive a compilable starter (`main.tex`, `content/`, `appendix/`, `algs/`, `figures/`, `tables/`, `references.bib`, `projectmacros.tex`, and `papermacros.sty`) for the chosen document type (`paper`, `poster`, or `slides`). Recognized title, author, and date fields from Overleaf's stock blank `main.tex` are preserved.
- **First setup of an existing manuscript** leaves its source files, macros and bibliography untouched.
- **Upgrades** use manifest hashes to refresh unchanged managed files, including a managed `papermacros.sty`. They preserve custom files and custom `AGENTS.md` content outside the four marker-managed blocks (see [`templates/README.md`](templates/README.md)), and stop before overwriting edited managed files.
- **`paper init --force`** reinstalls starter paths, saving backups of differing files under `.paper/scaffold-backups/`.
- **`paper init --workflow-only`** refreshes `.paper/runtime/`, `.paper/WORKFLOW.md` and the manifest, fills missing configuration defaults and preserves manuscript sources, `papermacros.sty` and `.github/workflows/`. Omit type flags to preserve the existing `AGENTS.md`. Explicit `--poster` or `--slides` can replace an untouched default.

### Project settings (`.paper/config.json`)

`.paper/config.json` stores non-secret settings such as `document_type`, `base_branch`, `overleaf_project_id`, `root_tex`, `notify_provider`, `overleaf_exclude`, and a user-editable `project_name` (used for window titles and shell prompts independently of the LaTeX title). Custom fields are preserved across upgrades.

### Editing default templates

Default agent instructions live in [`templates/AGENTS.paper.md`](templates/AGENTS.paper.md), [`templates/AGENTS.poster.md`](templates/AGENTS.poster.md) and [`templates/AGENTS.slides.md`](templates/AGENTS.slides.md). After you [publish the tools](#installation), new projects use those templates. Existing projects adopt [managed block updates](templates/README.md) on `paper init`.

### Recovering an interrupted `paper create`

Keep the directory and inspect `git status`, `git remote -v` and `gh repo view OWNER/REPO`.

| Where creation stopped | How to continue |
| --- | --- |
| Remotes already match | Repeat `paper create` to run conservative `paper init`. Review, commit and run `paper backup`. |
| Clone finished before remote rename | Verify `origin` points to the intended Overleaf project, then run `git remote rename origin overleaf` and `paper init`. |
| GitHub creation failed | If `OWNER/REPO` is absent, commit local initialization and run `gh repo create OWNER/REPO --private --source=. --remote=github --push`. If it exists, verify its history before adding it as the `github` remote. |
| Push failed | Verify repository state, run `paper backup` and check with `paper doctor`. |

## Building, viewing, and Overleaf parity

`paper build [ROOT.tex]` runs `latexmk` on the selected document. It defaults to the pinned TeX manifest’s main document or `main.tex`. The PDF mirrors the source path under `output/`, so `notes/lower_bound.tex` produces `output/notes/lower_bound.pdf`. Ignore `/output/` in Git and keep PDF source figures versioned.

`paper view [ROOT.tex]` builds and opens the PDF. Set `PAPER_PDF_VIEWER` to choose an executable. The default is `workspace-read` when available, then `open` on macOS or Evince and `xdg-open` on Linux.

### Watching saved changes

`paper build --watch [ROOT.tex]` rebuilds on changes to sources and recorded TeX or BibTeX inputs (`.fls` and `.fdb_latexmk`), including generated figures and symlinks. Omit the root to watch every standalone document, including `main.tex` and `notes/*.tex`. Each scan checks file identities and reuses results for unchanged files.

Editor and Reader share one `paper watch` process per user. It runs each build in its own project, serializes builds within a project and handles different projects concurrently. A failed build stays local to that project.

```bash
paper watch register ROOT --client editor --pid EDITOR_PID   # idempotent for any path inside the repository
paper watch register ROOT --client reader --pid READER_PID
paper watch unregister ROOT --client editor                  # --all drops every client
paper watch status --json                                    # {"running", "pid", "projects": [{"root", "clients", "state", "building", "sources", "error"}]}
```

Registration resolves the Git root and requires `.paper/config.json` or a standalone `.tex` file. The watcher starts on first registration and exits after the last client leaves. With `--pid`, clients leave automatically when their processes exit. Each project uses the registering client’s `build.py`. Updating the watcher runtime in place reloads it with registrations intact. An existing `paper build --watch` keeps its project lock (`output/.latex/.project.watch.lock`) until exit, then the shared watcher takes over.

For diagnostics, check `~/.local/state/paper/watch.log` and the project’s compiler log `output/.latex/.watch.log`. The private socket is `$XDG_RUNTIME_DIR/paper/watch.sock` or `/tmp/paper-UID/watch.sock` when `XDG_RUNTIME_DIR` is unset.

### Build status and verification

The compiler writes `<stem>.build.json` alongside logs, auxiliary files and SyncTeX data under `output/.latex/`, mirroring source subdirectories. A failed build keeps the last valid PDF and matching SyncTeX map. Check the build status before relying on the displayed PDF.

Overleaf verification records its result separately in `output/.overleaf/status.json`. Editor and Reader show verification warnings only for the main document. Both flag a preview built with different TeX settings from the verified environment. A verification warning can accompany a successful local build.

With `workspace-overleaf`, `paper create`, `paper sync`, `paper publish` and local builds request verification. Builds schedule it in the background. Use `paper tex status` for details or `paper tex sync` to request a refresh. The [TeX environment guide](docs/tex_environment.md) covers frozen toolchain restoration, rendered page comparisons, caching, diagnostics and manual import with `paper tex capture` and `paper tex install`.

## Shared macros and revision tracking

Starter projects share `templates/latex/papermacros.sty`. Keep paper-specific notation in `projectmacros.tex`. See [`templates/latex/README.md`](templates/latex/README.md) for package options and usage rules.

| Operation | Command |
| --- | --- |
| Addition / deletion | `\AgentsIns{new}` · `\AgentsDel{old}` |
| Math replacement | `\AgentsReplaceMath{old}{new}` |
| Review comments | `\Agents[Model Name]{note}` · `\AgentsOut[Model Name]{note}` |

The `visible`, `applied`, and `reverted` package modes control PDF rendering only. Finalizing reviewed edits means updating the `.tex` source to permanently remove `\AgentsDel{...}` content and unwrap `\AgentsIns{...}` content for the agreed scope.

## Synchronization, clean Overleaf exports, and safety

A paper repository connects two remotes and can have feature branches.

```text
overleaf/<base>    collaborative manuscript on Overleaf
github/<base>      private mirror and trusted workflow source
github/<feature>   isolated work and backup
```

### Reconciliation rules

Start with a clean working tree. Run `paper sync` from the base branch. Local sync stops after step 1 without pushing. `paper start` runs step 1 before branching. `paper publish` runs all three steps.

1. **Reconciliation.** `paper` fetches both remotes, merges GitHub changes into the base and imports coauthor changes on manuscript paths. Identical manuscript trees skip redundant merges. Resolve conflicts before continuing.
2. **GitHub backup.** On a feature branch, `paper` merges its GitHub counterpart and the updated base, backs up the feature and fast-forwards the base. Both direct and feature publication back up the integrated base on GitHub.
3. **Overleaf export.** `paper` exports that exact backup with its committed exclusions, extending the reconciled Overleaf commit with linear history. A background fetch cannot change the chosen parent. Publication uses ordinary fast-forward pushes.

If a branch or exclusion changes during publication, review `git status` and rerun `paper publish` from the intended branch to include the new work. The GitHub backup may already be complete. Check the [cloud workflow](#cloud-execution) when working through GitHub alone.

For cleanup, `paper clear-feature-branches` lists eligibility by default. With `--all-merged` or explicit names it fetches GitHub and checks that both tips of each selected feature are merged into both local and GitHub bases. Checked-out and unmerged branches stay in place. GitHub deletions atomically check the reviewed tips, then `git branch -d` removes local branches. Overleaf stays untouched.

### Clean Overleaf exports

These defaults in `.paper/config.json` keep tooling and private files on GitHub only.

```json
{
  "overleaf_exclude": [".paper/", ".github/", ".codex/", ".agents/", ".vscode/", ".gitignore", "AGENTS.md", "tasks/", "notes/", "tools/", "references/", "README.md"],
  "overleaf_exclude_basenames": [".gitkeep"]
}
```

Paths are repository-relative, with no globs. Basenames apply at every depth. `references/` holds reading material and `references.bib` stays exported. Set both lists to `[]` for full-tree exports. Changes confined to excluded paths create no Overleaf commit.

`paper status` compares the last fetched manuscript state with Overleaf and reports GitHub backup separately. The terminal summary suggests a next command. Non-terminal output gives the full report and `--verbose` adds raw commit counts.

## Local workspaces

### Opening projects (`paper open` and `project-open`)

`paper open` opens a paper repository. `project-open` works with any directory, including non-Git projects.

```bash
paper open                            # open current paper using configured editor
paper open --terminal                 # Kitty + Micro + PDF viewer; builds via paper watch
paper open --vscode                   # VS Code window
paper open "journal extension"        # resolve a registered project alias (requires workspace-project)
project-open ~/repo/src/main.py       # open the project that owns a file (requires workspace-project)
paper open --hot                      # list recently used projects (requires workspace-project)
project-open --read index.md DIR      # open Markdown in workspace-read with a minimized editor
```

`paper open` checks the command flags first, then `PAPER_EDITOR`, then Git’s `paper.editor` setting. It defaults to `vscode`. Run `git config [--global] paper.editor terminal` to choose the terminal Editor. `project-open` defaults to `terminal`.

With `workspace-project`, exact registered paths and aliases take precedence over fuzzy matches. A failed launch leaves the recent-project list unchanged. Managed opens report partial success if Editor opens but Reader cannot confirm the document. Use `--no-reader` for an Editor-only launch.

### One Editor for all projects

The terminal launcher starts or reuses one Kitty window titled `Editor`, with a single Micro process and a private socket (`$XDG_RUNTIME_DIR/project-workspaces/editor.sock`, Linux app ID `workspace-editor`). `--new` opens a separate per-project window. Existing per-project Editors remain addressable by `--session` until closed.

- **Project shells** start on first activation. The active shell sits below Micro. Others keep running in a tab hidden by Kitty’s `tab_bar_filter` and skipped by tab navigation. Switching projects moves panes in one Kitty call and redraws once. Visibility and split height carry over. Scrollback is capped at 2,000 lines per pane.
- **Task tabs** (`project-terminal run`, Build, Experiments, SSH) join the end of their project’s group. Each Kitty pane carries `workspace_project=<root>`. The Build tab follows the [watcher log](#watching-saved-changes) for LaTeX projects.
- **Micro** calls `$WORKSPACE_EDITOR_PROJECT_HOOK` (`lib/editor_hook.py`) in the background. `HOOK ROOT` switches projects (empty for a loose file). `--opened ROOT` registers the first tab with `paper watch` and `--closed ROOT` unregisters the last. `--busy ROOT` lists shell and task activity before Micro asks to close a project.
- **`workspace-edit show-project ROOT`** selects the project and shell without activating the window. `project-terminal activate ROOT` selects the shell. `project-terminal close-project ROOT [--force]` closes the shell and task tabs, leaving Micro buffers intact.

| Shortcut | Action |
| --- | --- |
| **Ctrl+\`** | Toggle the bottom shell split, preserving processes and height |
| **Ctrl+Alt+Arrows** | Move between panes |
| **Ctrl+Shift+Z** | Zoom or restore the active pane |
| **Ctrl+Shift+R** | Resize with Kitty |
| **Ctrl+Shift+Enter** | Add a shell split |

Use `--focus` to activate Editor or, with `--read`, Reader. Without `workspace-desktop` a passive launch can leave the window minimized. Configure an optional placement hook in `~/.config/project-open/config.json` with `{"post_open": ["/path/to/hook"]}`. Pass `--no-post-open` to skip it.

### Adding task terminals (`project-terminal`)

Add tabs, splits or shared bottom docks to either kind of Editor window without sending keystrokes to active panes.

```bash
project-terminal list
project-terminal toggle [--show | --hide]
project-terminal run --project /path/to/paper --title Experiments --cwd /path/to/exp -- ./run.sh
project-terminal run --project /path/to/paper --dock --title Shell
```

Pass `--split` to split the editor tab (an inactive project's split waits with its shell), `--tab ID` to target a tab of a per-project window, `--dock` (requires Kitty 0.51+) for a resizable bottom dock shared across tabs, or `--focus` to switch focus. Commands run with literal arguments and drop to an interactive Bash shell on exit (wrap shell pipelines in `-- bash -lc '...'`).

### Guarded live editor control (`workspace-edit`)

With the companion Micro plugin, `workspace-edit` controls live buffers through a private local mailbox.

```bash
workspace-edit list --json
workspace-edit DIRECTORY [FILE ...] --line 42 --column 1
workspace-edit show-project ROOT
workspace-edit view FILE --line 42 --end-line 48 --highlight
workspace-edit status FILE --json
workspace-edit read FILE --line 1 --end-line 80 --json
workspace-edit apply FILE --expected-version SHA256 --edits-file edits.json
workspace-edit save FILE --expected-version SHA256
workspace-edit reload FILE [--discard --expected-version SHA256]
```

Use `--session ID` from `workspace-edit list` to require that exact live Editor. If the session is unavailable, the request stops. An inherited workspace ID is a routing hint.

1. Get the whole-buffer SHA-256 `version` from `status` or `read`.
2. Pass that version to `apply` with a JSON array of one-based `{"start":{"line":1,"column":1},"end":{"line":1,"column":4},"text":"..."}` edits. They form one atomic, undoable change in memory.
3. Use the updated version for `save`. Editor preserves undo history and cursor state. Both operations reject stale versions, disk conflicts and read-only buffers. Use `reload --discard` only to discard inspected edits deliberately, with their current version.

### Optional companion integrations

Core commands work standalone. Install companion commands on `PATH` for these integrations.

| Companion | Activated capabilities |
| --- | --- |
| `workspace-read` | Live PDF and Markdown viewer (`paper view`, `paper open`, `project-open --read`). |
| `workspace-project` | Project alias resolution (`paper open "alias"`), the project owning a file path, `--hot`, and `--list`. |
| `workspace-overleaf` | Automatic Overleaf HTTP capture and background parity checks (`paper tex sync`). |
| `workspace` (also `agents-workspace`) | [Task records](#repository-layout) and cross-machine import. |
| `workspace-desktop` | Passive window reveal without stealing keyboard focus when opening or reusing terminal workspaces. |
| Micro mailbox plugin | Workspace reuse, live buffer inspection, and guarded edits (`workspace-edit list/status/read/apply/save/reload/view`). |

## Cloud workflow and notifications

### Cloud execution

Name the GitHub remote `github`, including for cloud-only work. Use `git clone -o github REPOSITORY_URL` for a fresh checkout.

With `paper.execution=auto` (the default), `paper` uses cloud mode when the `overleaf` remote is absent. To force cloud mode, set `PAPER_EXECUTION=cloud` or configure the repository.

```bash
git config paper.execution cloud
```

Provide `GH_TOKEN` as a secret environment variable with GitHub Contents write and Actions read/write permissions. Keep it out of chats, commits and remote URLs.

In cloud mode, `paper sync` and `paper publish` run a trusted workflow from GitHub’s default branch. Sync updates the GitHub base and leaves Overleaf unchanged. Publication verifies the reviewed branch SHA and rejects feature changes to `.paper/` or `.github/`. Cloud agents need no Overleaf or notification credentials.

### Secrets and protected environments

The workflows use two protected environments on the default branch.

| Environment | Secrets | Purpose |
| --- | --- | --- |
| `paper-publish` | `OVERLEAF_TOKEN` | Fresh synchronization and explicit Overleaf publication. |
| `paper-notify` | `DISCORD_WEBHOOK_URL` (or selected provider secret) | Manual, preview, and publication notifications. |

Run `paper configure-ci` once per repository to create both environments and store `OVERLEAF_TOKEN` at a hidden prompt. You need repository admin access. Check that your GitHub plan (Pro, Team, Education or Enterprise) supports environments for private repositories.

### PDF previews and notifications

The `paper-preview` workflow compiles the main document from `.paper/tex_environment.json` when pinned, otherwise `root_tex`. It runs without secrets and uploads `paper.pdf` as a private GitHub Actions artifact for 14 days. The trusted `paper-notify` workflow sends a link to the artifact. You can also send a notification manually.

```bash
paper notify --title "Proof audit complete" \
  --message "The revised argument and checked PDF are ready." \
  --url "https://github.com/OWNER/REPOSITORY/actions/runs/RUN_ID/artifacts/ARTIFACT_ID"
```

**Setting up Discord (default)**

1. In your Discord channel, open **Edit Channel → Integrations → Webhooks → New Webhook** and copy the webhook URL.
2. Run this command in a private terminal inside the paper repository.
   ```bash
   paper configure-notifications --provider discord
   ```
   Paste the webhook URL at the hidden prompt (pass multiple `OWNER/REPO` arguments to configure several repositories at once).
3. Test delivery with `paper notify-test`.

`paper configure-notifications` also supports `--provider webhook` (generic JSON `{title, message, url}` via `PAPER_NOTIFY_WEBHOOK_URL`) and `--provider pushover` (`PAPER_PUSHOVER_USER_KEY`, `PAPER_PUSHOVER_APP_TOKEN` and optional `--device NAME`).

To disable notifications, set `"notify_provider": "none"` in `.paper/config.json` and run `paper configure-ci`, or set `PAPER_NOTIFY_PROVIDER=none` in GitHub’s `paper-notify` environment. Missing credentials skip automatic preview notifications with an Actions notice. Explicit `paper notify` calls require valid credentials.

## Validation

Run the suite from the repository root. It checks each Bash script separately.

```bash
python3 -m unittest discover -s tests -v
```
