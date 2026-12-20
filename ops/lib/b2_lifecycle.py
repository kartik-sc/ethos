#!/usr/bin/env python3
"""Checks that a Backblaze B2 bucket expires the uniquely named backup copies.

Every backup is uploaded under a new name and never overwritten, so no file version is ever
hidden by the application. A rule that only deletes *hidden* files ("keep prior versions for N
days", daysFromHidingToDeleting alone) therefore never removes anything. Expiry needs
daysFromUploadingToHiding as well.

    python3 b2_lifecycle.py        # reads BACKUP_RCLONE_REMOTE and RCLONE_CONFIG_OFFSITE_* from the environment

Exit status: 0 rules expire the copies, 1 they do not, 2 the rules could not be read, 3 not a B2 remote.
Credentials stay inside this process and are never printed.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MINIMUM_RETAIN_DAYS = 7
AUTHORIZE_URL = "https://api.backblazeb2.com/b2api/v3/b2_authorize_account"

HttpCall = Callable[
    [str, Mapping[str, str], Mapping[str, Any] | None], Mapping[str, Any]
]


@dataclass(frozen=True)
class Verdict:
    ok: bool
    message: str


def assess(
    rules: Sequence[Mapping[str, Any]], folder: str, minimum: int = MINIMUM_RETAIN_DAYS
) -> Verdict:
    path = f"{folder.strip('/')}/" if folder.strip("/") else ""
    covering = [
        rule for rule in rules if path.startswith(rule.get("fileNamePrefix") or "")
    ]
    if not covering:
        return Verdict(
            False,
            "no lifecycle rule covers the backup folder, so copies are kept forever",
        )
    rule = max(
        covering, key=lambda candidate: len(candidate.get("fileNamePrefix") or "")
    )
    hide = rule.get("daysFromUploadingToHiding")
    delete = rule.get("daysFromHidingToDeleting")
    if hide is None:
        return Verdict(
            False,
            "files are never hidden (daysFromUploadingToHiding is empty), so uniquely named copies never "
            "expire; this is what 'keep prior versions for N days' produces",
        )
    if hide < minimum:
        return Verdict(
            False,
            f"copies would be hidden after {hide} days, below the {minimum}-day minimum",
        )
    if delete is None:
        return Verdict(
            False,
            f"copies are hidden after {hide} days but hidden files are never deleted",
        )
    return Verdict(
        True, f"copies are hidden after {hide} days and deleted {delete} day(s) later"
    )


def http_json(
    url: str, headers: Mapping[str, str], body: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=dict(headers))
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch_rules(
    account: str, key: str, bucket: str, call: HttpCall = http_json
) -> list[Mapping[str, Any]]:
    token = base64.b64encode(f"{account}:{key}".encode()).decode()
    session = call(AUTHORIZE_URL, {"Authorization": f"Basic {token}"}, None)
    listing = call(
        f"{session['apiInfo']['storageApi']['apiUrl']}/b2api/v3/b2_list_buckets",
        {"Authorization": session["authorizationToken"]},
        {"accountId": session["accountId"], "bucketName": bucket},
    )
    for entry in listing["buckets"]:
        if entry["bucketName"] == bucket:
            return list(entry.get("lifecycleRules") or [])
    raise LookupError(f"bucket {bucket} not visible to this key")


def split_remote(remote: str) -> tuple[str, str]:
    bucket, _, folder = remote.partition(":")[2].partition("/")
    return bucket, folder


def main(environ: Mapping[str, str] = os.environ) -> int:
    if environ.get("RCLONE_CONFIG_OFFSITE_TYPE") != "b2" or not environ.get(
        "BACKUP_RCLONE_REMOTE"
    ):
        print("not a Backblaze B2 remote; lifecycle rules not checked")
        return 3
    bucket, folder = split_remote(environ["BACKUP_RCLONE_REMOTE"])
    try:
        rules = fetch_rules(
            environ["RCLONE_CONFIG_OFFSITE_ACCOUNT"],
            environ["RCLONE_CONFIG_OFFSITE_KEY"],
            bucket,
        )
    except (KeyError, LookupError, OSError, ValueError) as error:
        print(
            f"could not read the bucket's lifecycle rules ({type(error).__name__}); check them in the B2 console"
        )
        return 2
    verdict = assess(rules, folder)
    print(verdict.message)
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main())
