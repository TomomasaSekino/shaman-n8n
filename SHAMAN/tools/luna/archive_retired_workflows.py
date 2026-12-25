#!/usr/bin/env python3
"""Archive retired SHAMAN n8n workflows and all available execution data, then delete."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from cleanup_pr100_n8n import Api, CleanupError, get, list_all

TARGETS = {
    "WWx2o0FaS0CHKGA7": "SHAMAN: OpenAI Eval",
    "1LiNuYORI1jQiBhe": "SHAMAN: Gemini 4 Eval",
    "XV9HAJXFlOt6SHXC": "SHAMAN: P1 v2 Research Comparison (isolated)",
    "5M8ojV1u5wpDmxRk": "SHAMAN: Connection Check",
}
PROTECTED = {
    "0hxaRjPczHWnBozO": "SHAMAN: Production",
    "LAzmmWKkS0ih5FFz": "SHAMAN: Prompt Eval",
}
TERMINAL = {"success", "error", "canceled", "crashed"}


def protect(api):
    if set(TARGETS) & set(PROTECTED):
        raise CleanupError("TARGET_IS_PROTECTED")
    for wid in PROTECTED:
        wf = get(api, "workflows", wid)
        if not wf or str(wf.get("id")) != wid or wf.get("active") is not True:
            raise CleanupError("PROTECTED_WORKFLOW_NOT_ACTIVE_" + wid)


def target(api, wid):
    wf = get(api, "workflows", wid)
    if wf is not None and (str(wf.get("id")) != wid or wf.get("name") != TARGETS[wid]
                           or wf.get("active") is not False):
        raise CleanupError("TARGET_ID_NAME_OR_ACTIVE_MISMATCH_" + wid)
    return wf


def execution_ids(api, wid):
    result = set()
    for row in list_all(api, "executions", {"workflowId": wid}):
        eid = str(row.get("id", ""))
        if (not eid.isdecimal() or str(row.get("workflowId")) != wid or eid in result
                or row.get("status") not in TERMINAL):
            raise CleanupError("EXECUTION_LIST_INVALID_OR_NOT_TERMINAL_" + wid)
        result.add(eid)
    return result


def full_execution(api, wid, eid):
    status, data = api.call("GET", "/executions/" + eid + "?includeData=true")
    if (status != 200 or not isinstance(data, dict) or str(data.get("id")) != eid
            or str(data.get("workflowId")) != wid or data.get("status") not in TERMINAL
            or "data" not in data):
        raise CleanupError("EXECUTION_DATA_INVALID_OR_UNAVAILABLE_" + eid)
    return data


def private_archive(root, payload):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = root.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise CleanupError("ARCHIVE_DIRECTORY_NOT_PRIVATE")
    folder = Path(tempfile.mkdtemp(prefix="retired-", dir=root))
    path = folder / "archive.json"
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    if path.read_bytes() != raw or json.loads(raw) != payload:
        raise CleanupError("ARCHIVE_READBACK_MISMATCH")
    # Ensure directory entries are durable as well as the contents.
    for directory in (folder, root):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    print("RETIRED_ARCHIVE_OK path=" + str(path) + " sha256=" +
          hashlib.sha256(raw).hexdigest() + " bytes=" + str(len(raw)), flush=True)
    return path


def cleanup(api, root):
    protect(api)
    # Reject same-name replacements; only the four recorded deployment IDs can be deleted.
    for wf in list_all(api, "workflows"):
        for wid, name in TARGETS.items():
            if wf.get("name") == name and str(wf.get("id")) != wid:
                raise CleanupError("RETIRED_NAME_ID_MISMATCH_" + wid)

    records = []
    for wid, name in TARGETS.items():
        wf = target(api, wid)
        ids = execution_ids(api, wid)
        if wf is None:
            if ids:
                raise CleanupError("ABSENT_WORKFLOW_HAS_EXECUTIONS_" + wid)
            continue
        executions = [full_execution(api, wid, eid) for eid in sorted(ids, key=int)]
        records.append({"workflow": wf, "executions": executions})
        print("RETIRED_ARCHIVE_COUNT id=" + wid + " name=" + name +
              " count=" + str(len(executions)), flush=True)
    if not records:
        print("RETIRED_ALL_ABSENT_NO_CHANGES")
        return None
    payload = {"schemaVersion": 1, "archivedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
               "workflows": records}
    path = private_archive(root, payload)
    # Full archive of all four before any destructive call. Recheck identities and execution sets.
    protect(api)
    for record in records:
        wf = record["workflow"]
        wid = str(wf["id"])
        if target(api, wid) != wf or execution_ids(api, wid) != {str(e["id"]) for e in record["executions"]}:
            raise CleanupError("TARGET_CHANGED_AFTER_ARCHIVE_" + wid)
    for record in records:
        wid = str(record["workflow"]["id"])
        if target(api, wid) is None:
            raise CleanupError("TARGET_DISAPPEARED_" + wid)
        for execution in record["executions"]:
            eid = str(execution["id"])
            full_execution(api, wid, eid)
            status, _ = api.call("DELETE", "/executions/" + eid)
            if status not in (200, 204, 404):
                raise CleanupError("EXECUTION_DELETE_FAILED_" + eid)
        if execution_ids(api, wid):
            raise CleanupError("EXECUTIONS_STILL_EXIST_" + wid)
        status, _ = api.call("DELETE", "/workflows/" + wid)
        if status not in (200, 204, 404) or get(api, "workflows", wid) is not None:
            raise CleanupError("WORKFLOW_DELETE_FAILED_" + wid)
        for execution in record["executions"]:
            if get(api, "executions", str(execution["id"])) is not None:
                raise CleanupError("EXECUTION_STILL_EXISTS_" + str(execution["id"]))
        if execution_ids(api, wid):
            raise CleanupError("EXECUTIONS_STILL_EXIST_" + wid)
        print("RETIRED_DELETED_OK id=" + wid + " count=" + str(len(record["executions"])), flush=True)
    protect(api)
    for wid in TARGETS:
        if target(api, wid) is not None:
            raise CleanupError("RETIRED_STILL_EXISTS_" + wid)
    print("RETIRED_CLEANUP_OK", flush=True)
    return path


def main():
    if os.environ.get("RUNNER_NAME") != "luna-shaman-deploy" or os.geteuid() == 0:
        raise CleanupError("WRONG_RUNNER")
    if Path("/etc/shaman-ci-isolated").exists():
        raise CleanupError("CI_RUNNER_FORBIDDEN")
    cleanup(Api(os.environ.get("N8N_DEPLOY_API_KEY")),
            Path.home() / ".local" / "share" / "shaman-retired-workflows")


if __name__ == "__main__":
    try:
        main()
    except CleanupError as exc:
        raise SystemExit("RETIRED_CLEANUP_FAILURE " + str(exc)) from None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # Never print raw execution data or API error bodies.
        raise SystemExit("RETIRED_CLEANUP_FAILURE " + type(exc).__name__) from None
