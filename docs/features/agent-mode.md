# Agent mode and workspace coding sessions

**What this covers:** how agent mode works in a workspace, which tools it can use, how shell/Python execution is bounded, how Git changes and worktrees work, and how interrupted runs recover.
**Who it is for:** users working on codebases with Zephyrus, and developers changing the agent runtime.

Agent mode has no fixed round or tool count by default. A positive configured limit still applies. Cancellation, repeated calls without progress, context limits and subprocess timeouts can end work.

## Workspace selection

Select a project folder in Agent mode. The folder picker uses the Windows or macOS folder dialog, Zenity or KDialog on Linux, or the server folder browser for remote sessions. The selected workspace confines file tools and is the starting directory for shell commands. Shell commands are not sandboxed by default and run with the OS permissions of the account running Zephyrus.

The workspace API is admin-only: `POST /api/workspace/pick`, `GET /api/workspace/pick/{ticket}`, `GET /api/workspace/browse`, `GET /api/workspace/vet`, and `POST /api/workspace/git`. See [Endpoint reference](../api/endpoints.md).

## Tools in agent mode

Agent mode exposes the tool schemas allowed by the current turn policy. Common tools include `bash`, `python`, `read_file`, `write_file`, `edit_file`, `grep`, `glob`, `ls`, `get_workspace`, `web_search`, `web_fetch`, document tools, memory/skill tools, notes/calendar/task tools, research tools, Cookbook tools, and subagent tools when enabled. The exact list is in `src/tool_schemas.py` and `src/tool_index.py`.

Tool calls are shown as rows in the chat. Select a row to inspect input, output, or diff. Failed calls keep a visible status and start collapsed. A row opened while running stays open when it finishes. Groups of completed actions and consecutive edits to one file can be expanded. Raw search queries stay in the details. A terminal silent for 30 seconds displays a notice even when collapsed.

## Git changes and worktrees

Select the folder that contains the project's Git repository. Changes opens inside the chat when you send a message with a project selected, even if no coding tool runs. Use **Changes** beside Activity to hide or reopen it. Once hidden, it stays closed for the selected workspace until you reopen it or reload the page. Select an edited text file to read its patch. Green and red numbers count lines added and removed since the last commit, including edits made outside Zephyrus. New untracked files are listed without a preview. Ignored files, submodule contents and protected paths are excluded. Use **Refresh** after editing elsewhere.

On a native local installation with Git, select the project name and choose **New worktree**. Pick a branch name or keep the suggestion, then select **Create and open**. Git starts from the last commit. Uncommitted files, local secrets and installed dependencies stay behind. Zephyrus creates a sibling folder named `zephyrus-<id>`, so the project's parent must be writable. Select the project name again and choose **Back to original** to return. Returning keeps both copies. Use Git to commit, merge or remove them yourself.

Worktrees share repository history and Git settings. They do not isolate shell commands. The feature requires admin or single-user access. Select a trusted repository with a normal Git directory. Projects using external filters or linked metadata outside Zephyrus may be unavailable.

Docker supports Changes on the mounted project. Creating linked worktrees is disabled there. The current images cannot resolve Windows relative worktree metadata, and switching the Docker project restarts services for all chats.

The Git service lives in `services/workspace_git.py`; the route is `POST /api/workspace/git` with actions `summary`, `info`, and `create`.

## Chat activity

For recognized foreground shell tests such as python -m unittest, pytest, npm test, go test, cargo test and dotnet test, agent_test_idle_seconds defaults to 120. Set it to 0 to disable idle termination or increase it up to 3600 for quiet suites. Any stdout or stderr resets the idle timer. Output buffering or pipes can hide progress. The separate one-hour command deadline still applies. Long output keeps the beginning and end.

## Execution boundaries

Turning off Shell and Python access disables both native tools. Host execution is the default. The environment allowlist reduces inherited secrets. Git discovery stops at the parent of the active workspace. Host commands still have the OS permissions of the account running Zephyrus. Use a dedicated restricted OS account for untrusted projects.

For opt-in container execution, set ZEPHYRUS_AGENT_CONTAINER_IMAGE to a trusted, locally installed Linux image with sh and python3 before server startup. Docker must be available on PATH. Native foreground shell and Python commands mount the active workspace read-write at /workspace. The container has a read-only root filesystem, writable temporary storage, no network and resource limits. Ensure the selected numeric user can write the workspace. Detached shell jobs are disabled in this mode. Container startup failure returns an error. This setting does not contain separate MCP tools or the server itself.

## Persistent Docker Desktop runner

For a Compose deployment on Windows, build the coding image once from the repository root with PowerShell.

```powershell
Get-Content -Raw Dockerfile.agent | docker build -t zephyrus-agent:1.0 -
```

Add these settings to the local .env file, adjusting the path to an existing dedicated project directory. Use a colon instead of a semicolon between Compose file names on Linux.

```dotenv
COMPOSE_FILE=docker-compose.yml;docker/agent.yml
AGENT_WORKSPACE=D:/Projects/Zephyrus-Docker-Test
```

Run `docker compose up -d --build`. The overlay adds a persistent agent service to the five application services. Both the app and agent mount the selected directory at /workspace. Select Agent mode, open the folder picker, choose **Use this folder**, and enable shell and Python access for trusted work. Select /workspace again if a browser saved a previous Windows path. Commands use Linux paths and sh.

On Windows, double-click **Start Workspace Picker.cmd** in the checkout once per Windows sign-in. It starts a background Python helper in your desktop session and opens no network ports. Use the app at http://localhost:7000 or http://127.0.0.1:7000 as an administrator. Click the folder button in Agent mode. Selecting the current folder keeps the containers running. Cancel leaves the workspace unchanged. Selecting another folder opens a Windows confirmation before restarting the app and coding containers for all chats. Finish ongoing tasks first, then refresh any other open tabs after switching. Use a separate writable local project directory outside the Zephyrus checkout.

The helper receives a request ID through a shared control directory. Only the native Windows dialog supplies the path. It updates the existing AGENT_WORKSPACE line in .env and tries to restore the previous mount if Docker fails. Without the helper, the folder button still offers the current Docker mount. Avoid opening the live SQLite database from Windows while the Docker app is running.

To change projects manually, finish outstanding runs, update AGENT_WORKSPACE and run `docker compose up -d` again. Confirm the selected folder before resuming a previous chat. Changes under /workspace affect the actual host files. Mount only one intended project and keep credentials, application data and unrelated checkouts elsewhere.

The app sends native commands through a private Unix socket. The runner has no Docker socket or external network, uses a non-root user and has a read-only root. It shares the same resource limits as the temporary runner. Sessions share the mounted project, running container and temporary directory. This is suitable for one trusted operator. It does not isolate mutually untrusted projects or users. Restart the agent service to clear temporary state after outstanding commands finish. Changes to the bridge script also require restarting the agent service. The app and runner must use the same non-root PUID and PGID.

Check the deployment with `docker compose ps`. From PowerShell, use the following test with the default UID and GID.

```powershell
Get-Content -Raw scripts/check_compose_agent.py | docker compose exec -T --user 1000:1000 zephyrus python -
```

The check creates a temporary test directory in /workspace, verifies file sharing, exercises Python and pytest, and checks cancellation. If the runner is unreachable, native commands return exit code 125. Each request uses the service configured for that app process. Running the Windows Uvicorn launcher separately uses the temporary-container workflow and competes for port 7000.

## Recovery and context

For interrupted persisted workspace runs with a checkpoint, send continue, resume, keep going or carry on in the same chat and workspace. The Agent receives up to 16 recent action summaries and should inspect current files before resuming. Processes are not restarted automatically. Successful saves clear the checkpoint.

Recognized coding tasks narrow the available tools and reuse schema construction within a turn. Independent workspace reads can overlap. A reported test pass may trigger an evidence check. It cannot prove test coverage or catch every misleading command.

After a recognized shell test fails, the Agent compares file paths and returned content with its 32 most recent successful reads. Two duplicate results trigger a single round that offers the other authorized tools and repeats the latest test diagnostics as untrusted context. This applies when the model uses native tool schemas and another tool is available. File reads return on the following round. A successful file edit or passing test clears the pending intervention. There is no additional step limit.

ZEPHYRUS_COMPACT_WORKSPACE_HISTORY=1 enables experimental extra compression for older tool rounds. Leave it unset for normal context management. In a Windows queue benchmark the experimental mode contributed to repeated reads and incomplete work.
