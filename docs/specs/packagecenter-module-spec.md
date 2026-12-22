# Package Center Module — Tool Specifications

> **Version:** 0.1 | **Updated:** 2026-12-21. 3 READ + 6 WRITE tools over DSM's Package Center (`SYNO.Core.Package*`), implemented in `src/mcp_synology/modules/packagecenter/`.
> **Parent doc:** `docs/specs/architecture.md`
>
> **API names, versions and methods verified; parameters not yet verified on a live DSM.** Every API this module calls is on all five captured `SYNO.API.Info` lists (`tests/modules/fixtures/api_info`: DSM 7.1 to 7.4.1 and a real NAS on 7.1.1), at the version range the module uses, and every method it calls is on DSM 7's own definition of that API (`SYNO.Core.Package.lib`, as published in kwent/syno's `definitions/7.x`). The parameters come from published clients and Package Center's own page, as each section says; no request or reply of this module has been captured. The open items at the end are what a first capture must settle.
>
> Kept in sync with the code by `tests/test_module_specs.py`: tool headings, permission tiers, parameter names and the exact LLM-facing descriptions must match what ships.

## Sources

- **DSM's definitions** (`SYNO.Core.Package.lib`, DSM 7): `Core.Package` v1 `list`, `list_status`, `get`, `feasibility_check`, v2 `list`; `Control` v1 `start`, `stop`; `Feed` v1 `list`, `set`, `add`, `delete`; `Server` v1 `list`, `check`, `get_hash`, v2 `list`; `Installation` v1 `status`, `cancel`, `check`, `upload`, `install`, `clean`, `delete`, `get_queue`, v2 `check`; `Installation.Download` v1 `check`; `Uninstallation` v1 `uninstall`. Every one is for `admin.local`, `admin.domain` and `admin.ldap` only.
- **[N]** N4S4/synology-api, `synology_api/core_package.py`: `list` v2 with `additional` and `ignore_hidden`; `get` with sample replies; `Server list` (`blforcereload`, `blloadothers`); the download (`Installation install {operation: "install", type: 0, blqinst, url, name, checksum, filesize}` → `taskid` `@SYNOPKG_DOWNLOAD_<id>`), `status {task_id}`, `Installation.Download check {taskid}` → `filename`, `Installation check` → `volume_path`, and the second `install` with `path` and `volume_path`; `Uninstallation uninstall {id, dsm_apps}`.
- **[A]** acato/synology-mcp `packages.py`, written against DSM 7.3.2 by reading Package Center's own page (`PkgManApp.js`): the download's full parameters (`name, is_syno, beta, url, checksum, filesize, type, blqinst, operation`) from the catalog row (`link`, `md5`, `size`, `type`, `beta`, `source`, `qinst`); `operation` is `install` or `upgrade`; `get` at v1 (v2 answers 103 on 7.3); `uninstall {id, dsm_apps}`; `install_from_server` (DSM 6) answers 103.

## Module Metadata

```python
MODULE_INFO = ModuleInfo(
    name="packagecenter",
    description="Package Center: installed packages, updates, the catalog and package sources",
    needs="a DSM administrator account",
    required_apis=[
        ApiRequirement(api_name="SYNO.Core.Package", min_version=2),
        ApiRequirement(api_name="SYNO.Core.Package.Server", min_version=2, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Feed", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Control", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Installation", min_version=2, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Installation.Download", min_version=1, optional=True),
        ApiRequirement(api_name="SYNO.Core.Package.Uninstallation", min_version=1, optional=True),
    ],
)
```

Package Center is part of DSM, so the module has no `package`. `Installation` is listed at v2 because `install_package` sends `check` at v2 for the default volume.

## Shared rules

- **Administrator only.** DSM's definitions allow only administrators; a 105 is `permission_denied` naming that requirement.
- **Version and encoding.** Calls are pinned: `Core.Package list` and `Server list` at v2, `Installation check` at v2, everything else at v1 (`get` at v1, as [A] found v2 answers 103). The APIs are JSON-format, so IDs, URLs, names and paths go through `dsm_str()`, lists as one JSON array, booleans as `true`/`false`.
- **Transport.** GET, as for the other read-mostly modules.
- **Packages** are named by ID, or by a display name matching exactly one package when case is ignored.
- **The catalog** is `Server list` v2 with `blloadothers: true`, so it holds the packages of every source added to Package Center beside Synology's. A row's source is `Synology` unless its `source` names another.
- **Versions** compare by the numbers before the first hyphen, zeros at the end aside (1.2 is 1.2.0), then by the build after it: 1.2.1-0500 is newer than 1.2-0600.
- **Read back.** A read that fails after DSM accepted a write doesn't make the write a failure: the reply says the result couldn't be confirmed (`modules/write_replies.py`).
- **Background tasks.** A package's start or stop isn't a background task. A download is: see below.

## Installing and updating

Package Center installs a catalog package in two steps ([N]): it downloads the package (`Installation install` with the catalog row's link, checksum and size, and `operation` `install` or `upgrade` [A]), followed with `Installation status` until `finished`; then it installs the downloaded file, which `Installation.Download check` names (`filename`), with a second `Installation install` carrying its `path` (and, for a new package, the `volume_path` `Installation check` v2 proposes). [A] reports the first step alone installing on DSM 7.3.2, so after the download the installed list is read again, and the second step is sent only when the package isn't yet at the new version (or isn't installed). An installation can outlast the read timeout, so when the second step gets no answer the installed list still decides, and a reply for a package that isn't there yet says DSM gave no answer and it may still be installing.

- **Signatures.** `check_codesign` is true for Synology's packages and false for other sources', whose packages are rarely signed; `force` is false.
- **Time.** The download is followed for at most 40 s (`DOWNLOAD_WAIT`, under an MCP client's usual 60 s). If it's still running, the reply says so with its progress and that calling the tool again finishes it: the next call asks `status` for the task `@SYNOPKG_DOWNLOAD_<id>` first, picks up a download still running rather than starting another, and installs one that has finished. A finished one is downloaded again only if it failed, its `remote_link` or the `version` `Installation.Download check` gives isn't the catalog row's (an earlier version's task), or `check` names no file.
- **Status errors.** DSM's code for "no such task" isn't captured (open item 1). Before a download, any error means there's none to pick up; after it was started, an error is never read as its end. The read is tried again, and after three in a row (`STATUS_FAILURES`) the installed list decides: a package at the new version is done (DSM installed it), and otherwise the reply says the status couldn't be read and nothing was installed.
- **Dependencies.** A catalog row's `deppkgs` ([N] installs them first) that aren't installed refuse the call, naming them, before any download: DSM installs only the package asked for.
- **Read back.** Each tool ends by reading the installed list: the reply reports the version it finds, and a version that hasn't changed (or a package still missing) as possibly still installing, not as done.
- **Not offered:** a package whose installation asks for a license or settings (its wizard), manual `.spk` uploads, and changing Package Center's trust level.

## HTTP transport

Over HTTP, `install_package`, `uninstall_package`, `add_package_source` and `delete_package_source` are in `web/settings.py` `DEFAULT_WITHHELD_TOOLS`: each changes what software runs on the NAS. The server leaves them out whatever the config's permission allows, unless `HTTP_WITHHELD_TOOLS` says otherwise, and the instructions name them as held back. `control_package` and `update_package` stay available at `permission: write`, each with a guard of its own: `control_package` refuses to stop the Container Manager this server runs in, and `update_package` never takes another publisher's package. `HTTP_WITHHELD_TOOLS` replaces the whole default list, so at startup the server logs a warning naming each default tool it does serve.

## Tools

### 1. `list_packages`

**Permission tier:** READ

**DSM API:** `Core.Package list` v2 `{additional: ["status", "startable", "dependent_packages", "install_type", "maintainer", "distributor"], ignore_hidden: false}`; with `check_updates`, `Core.Package.Server list` v2 `{blforcereload: false, blloadothers: true}` (optional)

**Tool description (LLM-facing):**
> List the packages installed on the NAS: name, ID, version, status (running or stopped) and,
> unless check_updates is false, the newer version Package Center's catalog offers, from Synology
> and from any added package source. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `check_updates` | bool | True | Look up newer versions in the catalog (default true; slower). |

An update is the version `update_package` would install. A newer version nothing shows to be by the installed package's own publisher isn't listed as one, but named in a note. When the catalog can't be read or gets no answer (DSM asks every added source for it), the table still comes, its update column empty, with a note. One third-party client reports that `list` v2 sends no `status` on DSM 7.3 when `additional` doesn't ask for it (open item 2); the column shows `unknown` when DSM leaves it out.

---

### 2. `browse_packages`

**Permission tier:** READ

**DSM API:** `Core.Package.Server list` v2 `{blforcereload: false, blloadothers: true}`; `Core.Package list` v2

**Tool description (LLM-facing):**
> Browse Package Center's catalog: Synology's packages and those of the package sources added to
> Package Center (SynoCommunity, for example), with version, source and whether each is installed.
> Search by name, ID or description, or by source. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `query` | str \| None | None | Show only packages whose name, ID or description holds this. |
| `source` | str \| None | None | Show only packages from a source whose name holds this (`Synology`). |
| `include_beta` | bool | False | Include beta releases (default false). |
| `offset` | int | 0 | Skip this many packages. |
| `limit` | int | 50 | Show at most this many (1–200). |

`blloadothers` brings in the packages of every source added to Package Center; `beta_packages` are marked beta and left out unless `include_beta`. `query` matches the ID, name and description, case ignored; `source` the source's name. A `limit` outside 1–200 or a negative `offset` is refused before any call.

---

### 3. `list_package_sources`

**Permission tier:** READ

**DSM API:** `Core.Package.Feed list`

**Tool description (LLM-facing):**
> List the package sources added to Package Center (Settings > Package Sources): name and
> location. Synology's own source is always there and isn't listed. Needs a DSM administrator
> account.

**Parameters:** None.

The reply's shape isn't captured (open item 4): the tool takes a list, or the list under `items`, `feeds` or `list`, each entry's location from `feed` or `url`.

---

### 4. `control_package`

**Permission tier:** WRITE

**DSM API:** `Core.Package list` v2 (to find it); `Core.Package.Control start|stop {id}`; `Core.Package get {id, additional: ["status"]}` for the status

**Tool description (LLM-facing):**
> Start or stop an installed package, and report its status afterwards. Stopping a package stops
> what it serves. Refuses to stop Container Manager when this server runs in it. Needs a DSM
> administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `package` | str | required | The installed package's ID (or name), as list_packages shows it. |
| `action` | `start` \| `stop` | required | `start` or `stop`. |

A package is named by ID, or by a name matching one installed package when case is ignored. A package DSM marks not `startable` is refused with `not_supported`, and so is stopping Container Manager (`ContainerManager`, or `Docker` before DSM 7.2) when this server's own container is on this NAS, or when the server runs in Docker and `Docker.Container list` can't be read, so it can't be told (`core/own_container.py`). Like a container's, a package's start isn't a background task: the method is the action, passed as a variable.

---

### 5. `update_package`

**Permission tier:** WRITE

**DSM API:** `Core.Package list` v2; `Core.Package.Server list` v2; `Core.Package.Installation status {task_id}`; `Core.Package.Installation install {name, is_syno, beta, url, checksum, filesize, type: 0, blqinst, operation: "upgrade"}`; `Core.Package.Installation.Download check {taskid}`; `Core.Package.Installation install {type: 0, path, check_codesign, force: false, installrunpackage: true, extra_values: {}, operation: "upgrade"}`

**Tool description (LLM-facing):**
> Update an installed package to the newest version in Package Center's catalog (Synology's or the
> package source it came from), never to another publisher's package of the same ID. Follows the
> download for up to 40 seconds; if it's still downloading, calling again later finishes it. The
> package restarts during the update. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `package` | str | required | The installed package's ID (or name), as list_packages shows it. |

See "Installing and updating" above. DSM doesn't say which source a package came from, and any added source can offer any ID, so the catalog row is chosen by publisher (`helpers.py` `own_offer`): the highest stable version whose `maintainer` and `distributor` are the installed package's, wherever both name one. Of several, Synology's own goes first, as DSM checks its signature; the same publisher's rows from several other sources decide nothing. Without anything to compare, a row counts only when a single source offers the ID. When no row counts, nothing changes, and the reply names the sources. A package already at the catalog's version, or not in the catalog at all, changes nothing and says so.

---

### 6. `install_package`

**Permission tier:** WRITE

**DSM API:** as `update_package`, with `operation: "install"`, and `Core.Package.Installation check` v2 `{id}` for the default volume (`volume_path`) before the second step

**Tool description (LLM-facing):**
> Install a package from Package Center's catalog (Synology's or an added package source), on the
> default volume. Follows the download for up to 40 seconds; if it's still downloading, calling
> again later finishes it. A package that needs a license or settings during installation must be
> installed in Package Center, and the packages it depends on must be installed first. Needs a
> DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `package` | str | required | The package's ID (or name), as browse_packages shows it. |

Refuses a package already installed (use `update_package`) and one not in the catalog. A package whose installation asks for a license or settings (its wizard) can't be installed this way: the installed list is read back, and a package still missing is reported as possibly still installing or needing Package Center. Withheld over HTTP by default.

---

### 7. `uninstall_package`

**Permission tier:** WRITE

**DSM API:** `Core.Package list` v2; `Core.Package.Uninstallation uninstall {id, dsm_apps: ""}`; `Core.Package list` v2 again

**Tool description (LLM-facing):**
> Uninstall a package. Refuses one DSM links with another installed package, since one may need
> the other, and Container Manager when this server runs in it. What the package stored in its own
> folders may be removed with it. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `package` | str | required | The installed package's ID (or name), as list_packages shows it. |

Refuses a package that names another installed package among its `dependent_packages`, or is named by one: which of the two needs the other isn't captured (open item 5), so until it is, a package with an installed dependency can only be uninstalled in Package Center. Container Manager is refused as in `control_package`. The parameters are Package Center's own (`{id, dsm_apps}`, read from its page by a third-party client on DSM 7.3.2). Withheld over HTTP by default.

---

### 8. `add_package_source`

**Permission tier:** WRITE

**DSM API:** `Core.Package.Feed list`; `Core.Package.Feed add {name, feed}`; `Core.Package.Feed list` again

**Tool description (LLM-facing):**
> Add a package source to Package Center (as Settings > Package Sources does), so its packages
> show in browse_packages and can be installed. Only add a source the user trusts. Needs a DSM
> administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `name` | str | required | A name for the source (`SynoCommunity`). |
| `url` | str | required | The source's location (`https://packages.synocommunity.com`). |

The location must be http or https with no user name in it; a plain-http source is added with a warning that its packages could be altered on the way. A location already listed changes nothing. `add`'s parameter names aren't captured (open item 4), so the list is read back and a missing source is reported as not added. Whether DSM installs the source's packages still depends on Package Center's trust level, which this module doesn't change. Withheld over HTTP by default.

---

### 9. `delete_package_source`

**Permission tier:** WRITE

**DSM API:** `Core.Package.Feed list`; `Core.Package.Feed delete {list: [{name, feed}]}`; `Core.Package.Feed list` again

**Tool description (LLM-facing):**
> Delete a package source from Package Center. Packages installed from it stay installed but get
> no more updates from it. Needs a DSM administrator account.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `source` | str | required | The source's location or name, as list_package_sources shows it. |

Matches one source by location or name. `delete`'s parameter is unverified (open item 4); the list is read back. Withheld over HTTP by default.

---

## Open items

What a first capture must settle:

1. The download step's reply and `status` reply on DSM 7.2 and later, whether the first `install` already installs ([A]) or only downloads ([N]), and the code `status` answers for no such task.
2. Whether `Core.Package list` v2 sends `status` when `additional` asks for it on every DSM 7 version ([A] reports none on 7.3 without asking).
3. `Server list`'s rows: the field naming a third-party source, and the version field for packages from added sources.
4. `Feed list`'s reply, and `Feed add` and `delete`'s parameters.
5. What `dependent_packages` holds: a package's own dependencies or the packages that depend on it. Once known, `uninstall_package` needs to refuse only the second.
6. Which DSM errors the download and install steps answer for a full volume, a failed checksum or a package that needs its wizard.
