#!/usr/bin/env python3
"""
Generic OCI Always-Free Ampere A1 Auto-Provisioner for GitHub Actions.
Reads all tenancy/resource identifiers and credentials strictly from environment
variables and ~/.oci/config (populated from GitHub Encrypted Secrets at runtime).
"""
import json
import os
import random
import sys
import time
import urllib.request
import warnings
from datetime import datetime, timezone

warnings.filterwarnings("ignore")
import oci

FLAG_FILE = "a1_created.flag"


def log(msg: str):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{ts}] {msg}", flush=True)


def notify(webhook_url: str, message: str):
    if not webhook_url:
        return
    try:
        payload = json.dumps({"content": message, "text": message}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "oci-a1-hunter/1.0"},
        )
        with urllib.request.urlopen(req, timeout=10):
            pass
    except Exception as exc:
        log(f"[WARN] Webhook notification failed: {exc}")


def mark_created(info: str):
    with open(FLAG_FILE, "w", encoding="utf-8") as f:
        f.write(info + "\n")


def existing_a1_instance(compute, compartment_id: str):
    instances = compute.list_instances(compartment_id=compartment_id).data
    for inst in instances:
        if inst.shape == "VM.Standard.A1.Flex" and inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return inst
    return None


def main():
    config = oci.config.from_file()
    compartment_id = os.environ.get("OCI_COMPARTMENT_ID") or config["tenancy"]
    availability_domain = os.environ["OCI_AVAILABILITY_DOMAIN"]
    subnet_id = os.environ["OCI_SUBNET_ID"]
    image_id = os.environ["OCI_IMAGE_ID"]
    display_name = os.environ.get("OCI_DISPLAY_NAME", "paseo-orchestra")
    ocpus = float(os.environ.get("OCI_OCPUS", "2"))
    memory_gb = float(os.environ.get("OCI_MEMORY_GB", "12"))
    boot_volume_gb = int(os.environ.get("OCI_BOOT_VOLUME_GB", "100"))
    ssh_pub_path = os.path.expanduser(os.environ.get("SSH_PUBLIC_KEY_FILE", "~/.ssh/paseo_a1.pub"))
    interval = int(os.environ.get("INTERVAL_SECONDS", "90"))
    max_run_seconds = int(os.environ.get("MAX_RUN_SECONDS", "420"))
    webhook_url = os.environ.get("WEBHOOK_URL", "")

    if ocpus > 4 or memory_gb > 24:
        log("[ERROR] Safety guard: PAYG A1 free-allowance cap is 4 OCPU / 24 GB RAM.")
        sys.exit(1)

    with open(ssh_pub_path, "r", encoding="utf-8") as f:
        ssh_public_key = f.read().strip()

    compute = oci.core.ComputeClient(config)

    existing = existing_a1_instance(compute, compartment_id)
    if existing:
        msg = f"[OK] A1 instance already exists: {existing.display_name} ({existing.lifecycle_state})"
        log(msg)
        mark_created(msg)
        return

    launch_details = oci.core.models.LaunchInstanceDetails(
        compartment_id=compartment_id,
        availability_domain=availability_domain,
        fault_domain=None,
        display_name=display_name,
        shape="VM.Standard.A1.Flex",
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=ocpus,
            memory_in_gbs=memory_gb,
        ),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            source_type="image",
            image_id=image_id,
            boot_volume_size_in_gbs=boot_volume_gb,
            boot_volume_vpus_per_gb=10,
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id,
            assign_public_ip=True,
        ),
        metadata={"ssh_authorized_keys": ssh_public_key},
    )

    start_ts = time.monotonic()
    attempt = 0
    log(f"Starting CI A1 Hunter: {int(ocpus)} OCPU / {int(memory_gb)} GB / {boot_volume_gb} GB (window={max_run_seconds}s, interval={interval}s)")

    while True:
        attempt += 1
        try:
            resp = compute.launch_instance(launch_details)
            inst = resp.data
            msg = f"[SUCCESS] OCI Ampere A1 created on attempt #{attempt}! Name={inst.display_name}, State={inst.lifecycle_state}"
            log(msg)
            notify(webhook_url, msg)
            mark_created(msg)
            return
        except oci.exceptions.ServiceError as err:
            code = err.code or ""
            status = err.status
            msg = (err.message or "").replace("\n", " ")

            if status == 429 or "TooManyRequests" in code:
                interval = min(interval + 15, 120)
                backoff = 180 + random.randint(0, 20)
                elapsed = time.monotonic() - start_ts
                if elapsed + backoff >= max_run_seconds:
                    log(f"[#{attempt}] Rate limited (429). Run window ending; next schedule will retry.")
                    return
                log(f"[#{attempt}] Rate limited (429). Backing off {backoff}s and adjusting interval to {interval}s...")
                time.sleep(backoff)
            elif "Out of host capacity" in msg or "Out of capacity" in msg or status == 500:
                elapsed = time.monotonic() - start_ts
                sleep_sec = interval + random.randint(2, 8)
                if elapsed + sleep_sec >= max_run_seconds:
                    log(f"[#{attempt}] Out of capacity. Run window finished ({int(elapsed)}s, {attempt} attempts). Next schedule will continue.")
                    return
                log(f"[#{attempt}] Out of capacity. Sleeping {sleep_sec}s...")
                time.sleep(sleep_sec)
            elif "LimitExceeded" in code:
                log(f"[STOP] LimitExceeded: {msg}")
                notify(webhook_url, f"[STOP] A1 Hunter LimitExceeded: {msg}")
                sys.exit(1)
            else:
                log(f"[#{attempt}] Unexpected OCI error ({status} {code}): {msg}")
                sys.exit(1)
        except Exception as exc:
            log(f"[#{attempt}] Runtime error: {exc}")
            sys.exit(1)


if __name__ == "__main__":
    main()
