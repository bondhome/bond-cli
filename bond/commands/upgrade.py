import json
import sys
import time
from urllib.parse import urlparse

import requests

import bond.proto
from bond.database import BondDatabase


def get_branch_string(branch, target):
    if branch in ("alpha", "beta", "master"):
        return f"{branch}-{target}"
    elif branch == "trunk":
        return "trunk"
    else:
        return branch.replace("/", "-")


RELEASE_CHANNELS = ("alpha", "beta", "master", "trunk")
BUCKET = "bond-updates"
PRESIGN_EXPIRY_S = 3600


def is_release_channel(branch, target):
    """`branch` is the feed directory from get_branch_string()."""
    return branch == "trunk" or branch in (f"{c}-{target}" for c in RELEASE_CHANNELS)


def get_public_version(target, branch):
    """Latest build of a release channel, from the anonymous public feed."""
    url = f"https://s3.amazonaws.com/{BUCKET}/v2/{target}/{branch}/versions_internal.json"
    rsp = requests.get(url)
    if rsp.status_code != 200:
        raise SystemExit(
            f"Failed to find an upgrade for target {target} on branch {branch}"
        )
    return json.loads(rsp.content)["versions"][0]


def _s3_client():
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise SystemExit(
            "Installing a development-branch build needs boto3 and Bond AWS "
            "credentials: pip install boto3"
        )
    return boto3.client(
        "s3", region_name="us-east-1", config=Config(signature_version="s3v4")
    )


def get_private_version(target, branch):
    """Latest build of a development branch, read with the caller's AWS
    credentials. Firmware history is no longer publicly listed, so the image
    is handed to the device as a presigned URL rather than a public path."""
    from botocore.exceptions import BotoCoreError, ClientError

    s3 = _s3_client()
    prefix = f"v2/{target}/{branch}"
    feed = None
    try:
        for name in ("versions_archive.json", "versions_internal.json"):
            try:
                obj = s3.get_object(Bucket=BUCKET, Key=f"{prefix}/{name}")
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                    continue
                raise
            feed = json.loads(obj["Body"].read())
            break
    except (BotoCoreError, ClientError) as e:
        raise SystemExit(
            f"Could not read s3://{BUCKET}/{prefix}/ with your AWS credentials: {e}"
        )
    if not feed or not feed.get("versions"):
        raise SystemExit(
            f"Failed to find an upgrade for target {target} on branch {branch}"
        )
    version_obj = feed["versions"][0]
    key = version_obj["path"].lstrip("/")
    if key.startswith(f"{BUCKET}/"):
        key = key[len(BUCKET) + 1:]
    try:
        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": BUCKET, "Key": key},
            ExpiresIn=PRESIGN_EXPIRY_S,
        )
    except (BotoCoreError, ClientError) as e:
        raise SystemExit(f"Could not presign s3://{BUCKET}/{key}: {e}")
    return with_presigned_url(version_obj, url)


def with_presigned_url(version_obj, url):
    """Point a feed entry at a presigned URL. The device sends `path` verbatim
    as the request target and `host` as the Host header, and SigV4 signs the
    host, so both must come from the presigned URL itself."""
    parsed = urlparse(url)
    version_obj = dict(version_obj)
    version_obj["host"] = parsed.hostname
    version_obj["path"] = f"{parsed.path}?{parsed.query}"
    return version_obj


def get_s3_version(target, branch):
    if is_release_channel(branch, target):
        return get_public_version(target, branch)
    return get_private_version(target, branch)


def do_upgrade(bondid, version_obj):  # noqa: C901
    bond.proto.delete(bondid, topic="sys/upgrade")
    time.sleep(0.5)
    version_obj["port"] = "443"
    version_obj["http_port"] = "80"
    try:
        bond.proto.put(bondid, topic="sys/upgrade", body=version_obj)
    except:  # noqa: E722 - ignore bare except
        # TODO: when this ^ succeeds in starting an upgrade, it shouldn't be timing out
        # and raising an exception... and yet it is.
        pass
    for _ in range(120):
        time.sleep(1)
        try:
            rsp = bond.proto.get(bondid, topic="sys/upgrade")
        except requests.RequestException:
            sys.stdout.write(".")
            sys.stdout.flush()
            continue
        progress = rsp["b"]["progress"]
        print(f"Progress: {progress / 10}%")
        if rsp["s"] == 204 or progress == 1000:
            print("Upgrade installed.")
            break
    else:
        raise Exception("Download timeout")
    print("Rebooting...")
    try:
        bond.proto.put(bondid, topic="sys/reboot", timeout=0.5)
    except:  # noqa: E722 - ignore bare except
        pass
    for _ in range(120):
        time.sleep(1)

        # check for in progress return get on upgrade
        try:
            rsp = bond.proto.get(bondid, topic="sys/version", timeout=2)
        except requests.RequestException:
            sys.stdout.write(".")
            sys.stdout.flush()
            continue
        print("Reconnected!")
        break
    else:
        raise Exception("Download timeout")

    print(f"Your Bond is now on version {rsp['b']['fw_ver']}!")


class UpgradeCommand(object):
    subcmd = "upgrade"
    help = "Upgrade your Bond. Choose either a released firmware or a firmware from a specific branch"
    arguments = {
        "branch": {
            "help": "The branch. Release branches are 'trunk', 'alpha', 'beta', and 'master'. "
            "'master' is the version distributed by the mobile apps in the app stores, "
            "'alpha' and 'trunk' are for internal development use, and may be unstable. "
            "Any other branch installs its latest build and needs boto3 and Bond AWS credentials."
        },
        "--target": {
            "help": "override detected target. WARNING: changing targets usually causes "
            "devices to malfunction and may brick them."
        },
        "--force": {
            "help": "force upgrade with no input from user",
            "action": "store_true",
        },
        "--bond-id": {"help": "ignore selected Bond and use provided"},
    }

    def run(self, args):
        bond_id = args.bond_id or BondDatabase.get_assert_selected_bondid()
        print("Connecting to BOND...")
        sys_version = bond.proto.get(bond_id, topic="sys/version")["b"]
        target = sys_version["target"]
        current_ver = sys_version["fw_ver"]
        print(f"Detected Target: \t{target}")
        if args.target:
            print(f"Requested Target: \t{args.target}")
            if args.target != target:
                print("Detected and requested targets do not match!")
                print()
                print(
                    "WARNING: Changing targets usually causes devices to malfunction\n"
                    "and may permanently brick them due to bootloader incompatibilities.\n"
                    "\n"
                    "NOTE: The zermatt -> zermatt-2 transition happens automatically\n"
                    "during normal firmware upgrades. Do NOT manually override target\n"
                    "for this transition.\n"
                    "\n"
                    "Only proceed if you are a developer who understands the specific\n"
                    "bootloader and hardware implications of this target change."
                )
                print()
                response = input(
                    "Are you sure you know EXACTLY what you're doing? [N/yessir] "
                )
                if response != "yessir":
                    raise SystemExit("Yeah, best not to override the target anyways.")
                if input("Have your fire extinguisher ready? [N/y] ").lower() != "y":
                    raise SystemExit("Well, go find one!")
                target = args.target
                print("Target manually overridden.")

        branch = get_branch_string(args.branch, target)
        print(f"Selected Branch: \t{branch}")
        print(f"Current Version: \t{current_ver}")
        version_obj = get_s3_version(target, branch)
        new_ver = version_obj["version"]
        print(f"Installing Version: \t{new_ver}")
        if new_ver == current_ver:
            print("WARNING: Versions are identical.")
        if not args.force and input("Are you sure? [N/y] ").lower() != "y":
            raise SystemExit("Pfew. That was close. Aborting!")
        print("Requesting upgrade...")
        do_upgrade(bond_id, version_obj)
