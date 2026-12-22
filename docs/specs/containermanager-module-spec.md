# Container Manager Module — Tool Specifications

> **Version:** 0.1 | **Updated:** 2026-12-21. 7 READ + 6 WRITE tools over DSM's Container Manager (`SYNO.Docker.*`), implemented in `src/mcp_synology/modules/containermanager/`.
> **Parent doc:** `docs/specs/architecture.md`
>
> **Not yet verified on a live DSM.** No capture of Container Manager exists in this repository: none of the captured NASes (`tests/modules/fixtures/api_info`) has it installed, and Synology documents none of these APIs. The API names, methods and parameters below come from published clients that work against DSM 7.2–7.3, each read at its source, and every claim says which of them it rests on. The open items at the end are what a first capture must settle; until then the tests replay replies shaped as those clients show them.
>
> Kept in sync with the code by `tests/test_module_specs.py`: tool headings, permission tiers, parameter names and the exact LLM-facing descriptions must match what ships.

## Sources

- **[N]** N4S4/synology-api, `synology_api/docker_api.py`: `Container list` (`limit=-1`, `offset=0`, `type=all`), `Container.Resource get` with a sample reply, `Image list` with a sample reply, `Project list` and `get` with sample replies, `Container.Log get` with its parameters and a sample reply, `Container get`/`start`/`stop`/`restart`/`delete`.
- **[L]** LukeWinikates/synology-go, which reads the method lists from the package's own `SYNO.Docker.lib` on the NAS: `Container get`/`list`/`start`/`stop`/`restart` at v1 (reply types for `details` and `profile`), `Container.Log get` (with `sort_dir`, `from`, `to`, `level`, `keyword`), `Image pull_start`/`pull_status` (reply `task_id`; status `finished`, `downloaded`), `Image list`, `Project list`/`get`/`delete`, and the `*_stream` project methods.
- **[X]** Xboarder56/SynoDockerContainerUpgrade (a working DSM 7 updater): `Container stop`/`delete {preserve_profile: true, force: false}`/`start` with JSON-quoted names, `Image pull_start` returning `data.task_id`.
- **[D]** dansimau/dockwarden `docs/synology-api.md`: every `SYNO.Docker.*` API is JSON-format (values JSON-encoded, strings quoted); `Project` methods (`build_stream`, `start_stream`, `stop_stream`, `restart_stream`, `clean_stream`, and the non-streaming `build`, `start`, `stop`, `clean`); `*_stream` replies are plain text lines.
- **[B]** blog.differentpla.net (2025-07-12): Container Manager's own page sends `Project start_stream {id}` at v1; `synowebapi` runs `Project list` and `start` at v1.
- **[H]** Hoyass on cmeans/mcp-synology#268 (DSM 7.3.2): `Project list`, `get`, `build`, `start`, `stop` work for an administrator; `build` can answer an error and still create the containers, so the state after it should decide.

## Module Metadata

```python
MODULE_INFO = ModuleInfo(
    name="containermanager",
    description="Container Manager (Docker): containers, Compose projects, images and logs",
    package="Container Manager",
    needs="a DSM administrator account",
    required_apis=[
        ApiRequirement(api_name="SYNO.Docker.Container", min_version=1),
        ApiRequirement(api_name="SYNO.Docker.Container.Resource", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Container.Log", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Project", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Docker.Image", min_version=1, optional=True),
    ],
)
```

`SYNO.Docker.Container` is required: every tool but the project and image lists reads it. The others are optional, since the Docker package before DSM 7.2 has no `Project`, and `check` names any that's missing.

## Shared rules

- **Administrator only.** Container Manager answers only DSM administrators ([D]; community consensus, no official statement). A 105 is `permission_denied` naming that requirement, never a session problem. Every tool's description says so, and the module's `needs` puts it in the instructions' "not enabled" line.
- **Version and encoding.** Every call is sent at v1, the version every source sends, and pinned there (the client would otherwise send the NAS's highest). The APIs are JSON-format ([D]), so a name, ID, keyword, repository or tag goes through `dsm_str()`, and booleans as `true`/`false`.
- **Transport.** GET, as the community clients send them; a name or keyword holds nothing that shouldn't be in an access log, and nothing here is long.
- **Names and IDs.** Containers are addressed by name, DSM's own key ([N], [L], [X]); each tool lists the containers first and refuses an unknown name with `not_found` and the valid names. Projects are addressed by ID after a lookup by name or ID in `Project list`.
- **Text from the NAS.** Container names, log lines and compose files are NAS text, escaped by `_loads` like every reply; the instructions say so.
- **Secrets.** Environment variables' values are never shown, a container's command shows `***` for the value of any option or variable named like a credential (`--token`, `--requirepass`, `DB_PASSWORD=`), and a compose file comes only on request. A short option's value (`-p x`) isn't masked, since nothing tells it from any other. The server's redaction pass still runs on every reply.
- **The server's own container.** `control_container` (stop, restart), `control_project` (stop, restart, build), `delete_container` and `delete_project` refuse with `not_supported` what this server runs in: its container, the one whose network it shares (the Tailscale sidecar), and every container of their Compose project (`own_server.py`). Stopping one would cut the connection, with nothing left to start it again. `core/own_container.py` finds the IDs in `/proc/self/cgroup`, in the files Docker mounts under `/etc` (`/proc/self/mountinfo`; with a shared network, the sidecar's) and in Docker's default hostname, and they count only when `Container list` has them, so a server in Docker on another machine is held back from nothing. Outside Docker no call is made.
- **Read back.** Once DSM has accepted a write, a failed read after it is no failure of the write: the reply says DSM accepted it, that the result couldn't be confirmed, and which tool to check with (`modules/write_replies.py`). An error would invite sending it again.
- **Background tasks.** Starting a container or project isn't a background task: DSM answers once it's done. The method name is passed as a variable, which `tests/core/test_task_start.py` doesn't count. An image pull is a task on the NAS, followed for a bounded time and then handed off (see `pull_image`).

## Projects

Container Manager's own page runs a project's actions through `start_stream`, `stop_stream`, `build_stream` and the like ([B], [D], [L]), whose replies are plain text lines (Compose's output), not a DSM reply. Every reply here goes through `core/client/replies.py` `_loads`, which can't read them, so the module uses the non-streaming `start`, `stop` and `build` ([D], [H]). Restart is `stop`, then `start`: no non-streaming restart is reported.

An action waits up to 45 s for DSM in all (`ACTION_WAIT`; the client's default is 30 s, and Compose gives each container 10 s to stop), and a restart's `start` at least 10 s. When DSM doesn't answer in time, the action may still be under way: the reply says so with the project's status, not as an error. A restart whose `stop` got no answer goes on to `start` if the project then reads as `STOPPED`; otherwise the reply says the start wasn't sent and to send it. A restart whose `start` failed says the project is left stopped.

[H] reports that `build` can answer an error and still create the containers, so each action reads the project's status back from `Project list`, and the reply goes by it. `clean` (Compose's `down`, which also removes the project's volumes and networks) isn't offered.

## HTTP transport

Over HTTP, `delete_container`, `delete_project` and `delete_image` are in `web/settings.py` `DEFAULT_WITHHELD_TOOLS`, beside File Station's `delete_files`: the server leaves them out whatever the config's permission allows, unless `HTTP_WITHHELD_TOOLS` says otherwise, and the instructions name them as held back. `HTTP_WITHHELD_TOOLS` replaces the whole default list, so at startup the server logs a warning naming each default tool it does serve.

## Tools

### 1. `list_containers`

**Permission tier:** READ

**DSM API:** `Docker.Container list {limit: -1, offset: 0, type: "all"}`; `Docker.Container.Resource get` (optional: CPU and memory)

**Tool description (LLM-facing):**
> List Container Manager's containers: name, status (with the exit code of one that stopped), how
> long each has been up, its image, the Compose project it belongs to, and live CPU and memory
> use. Filter by running or stopped. Needs a DSM administrator account. For one container's ports,
> mounts, networks and restart policy, use get_container.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `status` | `all` \| `running` \| `stopped` | `all` | `all` (default), `running`, or `stopped` (any not running). |

Up for comes from `State.StartedAt` when DSM sends it, else from `up_time` (an epoch when it's above 10^9, else a count of seconds: open item 3). The project is the container's `com.docker.compose.project` label. A container's status adds its exit code when it isn't running, and says when Docker is restarting it or killed it for lack of memory. When `Resource get` fails or gets no answer, the table still comes, with a note under it.

---

### 2. `get_container`

**Permission tier:** READ

**DSM API:** `Docker.Container list` (to find it by name); `Docker.Container get {name}`

**Tool description (LLM-facing):**
> Get one container's details: status, start and finish times, restart count, image and image ID,
> project, command (with values of options named like credentials masked), restart policy,
> published ports, networks with addresses, mounts, memory limit, whether it's privileged, and the
> names (never the values) of its environment variables. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `name` | str | required | The container's name, as list_containers shows it. |

Containers are found by exact name (a leading `/` is dropped), or by Docker's ID or its first 12 characters or more; an unknown name is `not_found` listing the valid names. The reply is built from `data.details` (Docker's inspect output) and `data.profile` (DSM's own settings). Environment variables are shown by name only: their values often hold passwords, and the reply says so.

---

### 3. `get_container_logs`

**Permission tier:** READ

**DSM API:** `Docker.Container.Log get {name, from: "", to: "", level: "", keyword, sort_dir: "DESC", offset, limit}`

**Tool description (LLM-facing):**
> Get a container's recent log lines (stdout and stderr, with times), newest first from DSM and
> shown oldest first, optionally only lines holding a keyword. Page back with offset. Needs a DSM
> administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `name` | str | required | The container's name, as list_containers shows it. |
| `limit` | int | 100 | How many log lines to show (1–1000). |
| `offset` | int | 0 | Skip this many of the newest lines, to page back. |
| `keyword` | str \| None | None | Show only lines holding this text. |

A `limit` outside 1–1000 or a negative `offset` is refused before any DSM call (`core/paging.py` `check_range`). DSM returns the newest lines first; the reply shows them oldest first, as a terminal does, and its footer gives the next `offset` when DSM's `total` says there are older lines. Log text is text from the NAS (escaped by `_loads` like every reply).

---

### 4. `get_container_usage`

**Permission tier:** READ

**DSM API:** `Docker.Container.Resource get`

**Tool description (LLM-facing):**
> Get every container's live CPU use, memory use and memory as a share of the NAS's memory, as
> Container Manager reports them. Needs a DSM administrator account.

**Parameters:** None.

`memoryPercent` is DSM's share of the NAS's memory. Stopped containers report 0.

---

### 5. `list_projects`

**Permission tier:** READ

**DSM API:** `Docker.Project list` (a dict keyed by project ID)

**Tool description (LLM-facing):**
> List Container Manager's projects (Docker Compose): name, status (running, stopped, error), how
> many containers each has, its folder on the NAS and its ID. Needs a DSM administrator account.
> For a project's containers and compose file, use get_project.

**Parameters:** None.

The container count is the length of `containerIds`.

---

### 6. `get_project`

**Permission tier:** READ

**DSM API:** `Docker.Project list` (to find it by name); `Docker.Project get {id}`

**Tool description (LLM-facing):**
> Get one Container Manager project (Docker Compose): status, folder, created and updated times,
> web portal, each container with its service, status and image, and, on request, its compose
> file. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `project` | str | required | The project's name or ID, as list_projects shows it. |
| `include_compose` | bool | False | Also show the project's compose file (default false). |

A project is found by ID, exact name, or a name matching one project when case is ignored. `get` returns the project with `containers` (Docker inspect output) and `content`, the compose file, which is shown only with `include_compose=true`, since a compose file often holds passwords; the reply says when there is one to show. The file is shown with its line breaks, each line indented two spaces, so none can pass for a line of the reply: every reply's line breaks come escaped as `\n` (`core/client/replies.py`), which can't be told from a `\n` written in the file itself (`printf "a\n"`), so that one shows as a break too.

---

### 7. `list_images`

**Permission tier:** READ

**DSM API:** `Docker.Image list {limit: -1, offset: 0, show_dsm: false}`; `Docker.Container list` (which images are in use)

**Tool description (LLM-facing):**
> List the container images on the NAS: repository, tags, size, when each was created, whether DSM
> sees an update for it in the registry, and whether a container uses it. Needs a DSM
> administrator account.

**Parameters:** None.

"Update available" is DSM's `upgradable`. In use compares each container's `image` (`repo:tag`, or a bare repository for `latest`) with the image's tags.

---

### 8. `control_container`

**Permission tier:** WRITE

**DSM API:** `Docker.Container list`; `Docker.Container start|stop|restart {name}`; `Docker.Container list` again for the status

**Tool description (LLM-facing):**
> Start, stop or restart a container, and report its status afterwards. Stopping interrupts
> whatever the container serves. A container that belongs to a project is better started and
> stopped with control_project. Refuses to stop or restart the container this server itself runs
> in. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `name` | str | required | The container's name, as list_containers shows it. |
| `action` | `start` \| `stop` \| `restart` | required | `start`, `stop` or `restart`. |

Starting a running container or stopping a stopped one changes nothing and says so. DSM answers once Docker has done it, so this isn't a background task: the method is passed as a variable (the `action`), which `tests/core/test_task_start.py` doesn't count.

---

### 9. `control_project`

**Permission tier:** WRITE

**DSM API:** `Docker.Project list`; `Docker.Project start|stop|build {id}` (restart is `stop`, then `start`); `Docker.Project list` again for the status

**Tool description (LLM-facing):**
> Start, stop, restart or build a Container Manager project (Docker Compose), and report its
> status afterwards. Build creates the project's containers again from its compose file and the
> images on the NAS: use it after editing the compose file or pulling a newer image. What the
> containers stored outside their mounted folders and volumes is lost in a build, so confirm it
> with the user first. Stopping interrupts what the project serves. Refuses to stop, restart or
> build the project this server itself runs in. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `project` | str | required | The project's name or ID, as list_projects shows it. |
| `action` | `start` \| `stop` \| `restart` \| `build` | required | `start`, `stop`, `restart` or `build`. |

Marked destructive, for `build`. See "Projects" above for why the non-streaming methods are used and why the state is read back. A build that reports a DSM error while the project then reads as running is reported as such, not as a failure; any other error is `dsm_error`-class and not retryable, with the status the project is left in. After a build that leaves the project stopped, the reply says to start it.

---

### 10. `pull_image`

**Permission tier:** WRITE

**DSM API:** `Docker.Image list`; `Docker.Image pull_start {repository, tag}` → `task_id`; `Docker.Image pull_status {task_id}` every 2 s; `Docker.Image list` again

**Tool description (LLM-facing):**
> Pull a container image from the registry Container Manager uses (Docker Hub by default), for a
> new image or a newer version of one on the NAS. Follows the pull for up to 40 seconds, then
> leaves it running in Container Manager. A running container keeps its old image until it's
> recreated. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `repository` | str | required | The image's repository (`nginx`, `linuxserver/plex`); `name:tag` is taken too. |
| `tag` | str | `latest` | The image's tag (default `latest`). |

`repository` may be given as `name:tag`, which wins over the default tag. A repository with spaces or a leading `-`, or an empty tag, is refused before any call. The pull is followed for at most 40 s (`PULL_WAIT`, under an MCP client's usual 60 s) and then handed off: Container Manager keeps pulling, and the reply says so and not to start it again. A status read that fails says nothing about the pull: it's tried again, and after three in a row (`STATUS_FAILURES`) the reply says the status couldn't be read and the pull may still be under way. A pull DSM calls finished isn't known to have worked (open item 4), so the image list decides: without the image, the reply says the pull probably failed; with the same image ID as before, that it was up to date or failed. `docker.io/library/nginx`, `library/nginx` and `nginx` are one image there. No method to stop a pull is known, so a canceled call leaves the pull running, which changes nothing but the images on the NAS.

---

### 11. `delete_container`

**Permission tier:** WRITE

**DSM API:** `Docker.Container list`; `Docker.Container get {name}` (its project); `Docker.Container delete {name, force, preserve_profile}`

**Tool description (LLM-facing):**
> Delete a container that isn't part of a project. Refuses a running container unless force is
> true. What the container stored outside its mounted folders is lost. Needs a DSM administrator
> account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `name` | str | required | The container's name, as list_containers shows it. |
| `force` | bool | False | Delete it even while it runs (default false). |
| `keep_settings` | bool | False | Keep DSM's saved settings for it, so starting a container of that name creates it again from its image (default false). |

Refused, before any delete: a running container unless `force`, and a container that belongs to a Compose project (it's removed with its project, or recreated by a build). The project is the label in `list`, or in `get` when the list has none; when `get` has no labels either, it can't be told whether the container belongs to a project, and the delete is refused (open item 9). `keep_settings` is DSM's `preserve_profile`. Withheld over HTTP by default (`HTTP_WITHHELD_TOOLS`).

---

### 12. `delete_project`

**Permission tier:** WRITE

**DSM API:** `Docker.Project list`; `Docker.Project delete {id, preserve_content}`; `Docker.Project list` again

**Tool description (LLM-facing):**
> Delete a stopped Container Manager project (Docker Compose) from Container Manager. Refuses a
> running project. The files in its folder are kept unless delete_content is true. Needs a DSM
> administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `project` | str | required | The project's name or ID, as list_projects shows it. |
| `delete_content` | bool | False | Also delete the files in the project's folder on the NAS: its compose file and maybe the data beside it (default false). |

Refuses a running project. `preserve_content` is always sent, `true` unless `delete_content`: [N] describes it as keeping the compose file on disk, with a default of false. Whether the project's containers and folder go with it isn't captured (open item 6): the reply says the project is gone from Container Manager when `list` no longer has it and what DSM was asked to do with the files, and points to `list_files` for the folder. Withheld over HTTP by default.

---

### 13. `delete_image`

**Permission tier:** WRITE

**DSM API:** `Docker.Image list`; `Docker.Container list`; `Docker.Image delete {name, tag}`; `Docker.Image list` again

**Tool description (LLM-facing):**
> Delete a container image from the NAS. Refuses an image a container uses; it can be pulled again
> later. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `repository` | str | required | The image's repository (`nginx`, `linuxserver/plex`); `name:tag` is taken too. |
| `tag` | str | `latest` | The image's tag (default `latest`). |

Refuses an image that isn't on the NAS (listing the valid `repo:tag` values) and one a container uses. The parameter names are the least certain of the module (open item 5), so the image list is read again and a still-listed image is reported as not deleted. Withheld over HTTP by default.

---

## Open items

What a first capture on a NAS with Container Manager must settle:

1. `SYNO.API.Info` for `SYNO.Docker.*`: each API's version range and `requestFormat` (all sources send v1; none shows the list).
2. Whether every value must be JSON-quoted, as [D] and [X] do for names, or whether unquoted strings work too, as [L] sends `repository` and `tag`.
3. `up_time` in `Container list`: an epoch of the start or a count of seconds. The module prefers `State.StartedAt` and guesses from the size of `up_time` only without it.
4. `Image pull_status`'s reply in full, and whether a pull can be stopped.
5. `Image delete`'s parameters: [N] sends `name` and `tag` (unverified there too). The image list is read back after it.
6. `Project delete`: whether a project must be cleaned first, whether its containers go with it, and what `preserve_content` keeps and removes.
7. How `Project build`, `start` and `stop` report a failure, and how long `build` takes before DSM answers (a long build could outlast the client's timeout).
8. Whether a non-administrator with Container Manager's application privilege can use any of it.
9. Whether `Container list` carries each container's `Labels`: no source's sample of it shows them. `get` is read where a guard depends on them.
