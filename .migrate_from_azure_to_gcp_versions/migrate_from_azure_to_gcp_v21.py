#!/usr/bin/env python3
import requests
import configparser
import argparse
import json
import re
from collections import deque
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

MAX_DEPTH = 5
EXTRA_RESOURCE_TYPES = [
    "Task", "Coverage", "Condition", "MedicationRequest", "AllergyIntolerance",
    "Observation", "Procedure", "Immunization", "FamilyMemberHistory",
    "Encounter", "Appointment", "DiagnosticReport"
]

# ------------------------------
# Azure Authentication
# ------------------------------
def get_azure_token(tenant_id, client_id, client_secret, fhir_base_url):
    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    payload = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
        "scope": f"{fhir_base_url}/.default"
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    print("[INFO] Requesting Azure access token...")
    resp = requests.post(token_url, data=payload, headers=headers)
    resp.raise_for_status()
    token = resp.json()["access_token"]
    print("[INFO] ✅ Azure access token acquired.")
    return token

def fetch_from_azure(fhir_base_url, endpoint, bearer_token):
    url = f"{fhir_base_url}/{endpoint}"
    headers = {"Authorization": f"Bearer {bearer_token}", "Accept": "application/fhir+json"}
    resp = requests.get(url, headers=headers)
    resp.raise_for_status()
    return resp.json()

# ------------------------------
# GCP Authentication
# ------------------------------
def get_gcp_session(service_account_path):
    credentials = service_account.Credentials.from_service_account_file(
        service_account_path,
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    return AuthorizedSession(credentials)

def gcp_resource_exists(session, fhir_base_url, resource_type, resource_id):
    url = f"{fhir_base_url}/{resource_type}/{resource_id}"
    resp = session.get(url)
    return resp.status_code == 200

def upload_to_gcp(session, fhir_base_url, resource):
    rtype = resource.get("resourceType")
    rid = resource.get("id")
    if not rtype or not rid:
        return True
    url = f"{fhir_base_url}/{rtype}/{rid}"
    resp = session.put(url, json=resource)
    if resp.status_code in (200, 201):
        print(f"[UPLOAD] ✅ {rtype}/{rid}")
        return True
    else:
        print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code} - {resp.text}")
        return False

# ------------------------------
# Reference Handling
# ------------------------------
def clean_broken_references(resource):
    if isinstance(resource, dict):
        for key, value in resource.items():
            if key == "reference" and isinstance(value, str) and value.endswith("/NoReference"):
                resource[key] = None
            elif isinstance(value, (dict, list)):
                clean_broken_references(value)
    elif isinstance(resource, list):
        for item in resource:
            clean_broken_references(item)

def extract_references(resource):
    refs = set()
    if isinstance(resource, dict):
        for key, value in resource.items():
            if key == "reference" and isinstance(value, str) and "/" in value:
                if not value.endswith("/NoReference"):
                    refs.add(value)
            elif isinstance(value, (dict, list)):
                refs.update(extract_references(value))
    elif isinstance(resource, list):
        for item in resource:
            refs.update(extract_references(item))
    return refs

# ------------------------------
# Main Migration
# ------------------------------
def migrate_patient(patient_id, cfg):
    # Auth
    azure_token = get_azure_token(cfg["azure"]["tenant_id"], cfg["azure"]["client_id"],
                                  cfg["azure"]["client_secret"], cfg["azure"]["fhir_base_url"])
    gcp_session = get_gcp_session(cfg["gcp"]["service_account_path"])

    azure_base = cfg["azure"]["fhir_base_url"]
    gcp_base = cfg["gcp"]["fhir_base_url"]

    # Fetch $everything
    print(f"[INFO] Fetching $everything for Patient {patient_id}...")
    bundle = fetch_from_azure(azure_base, f"Patient/{patient_id}/$everything", azure_token)
    resources = {f"{e['resource']['resourceType']}/{e['resource']['id']}": e["resource"]
                 for e in bundle.get("entry", [])}

    # Fetch extra resources
    for rtype in EXTRA_RESOURCE_TYPES:
        print(f"[INFO] Fetching {rtype} for Patient {patient_id}...")
        extra_bundle = fetch_from_azure(azure_base, f"{rtype}?patient={patient_id}", azure_token)
        for e in extra_bundle.get("entry", []):
            res = e["resource"]
            resources[f"{res['resourceType']}/{res['id']}"] = res

    # Recursive dependency resolution
    depth = 0
    queue = deque(resources.values())
    while depth < MAX_DEPTH:
        print(f"[INFO] Resolving dependencies at depth {depth}...")
        new_refs = set()
        for res in list(queue):
            clean_broken_references(res)
            refs = extract_references(res)
            for ref in refs:
                if ref not in resources:
                    new_refs.add(ref)

        if not new_refs:
            break

        for ref in new_refs:
            try:
                fetched = fetch_from_azure(azure_base, ref, azure_token)
                rid = f"{fetched['resourceType']}/{fetched['id']}"
                resources[rid] = fetched
                queue.append(fetched)
                print(f"[FETCH] Added {rid}")
            except requests.HTTPError as e:
                print(f"[WARN] Could not fetch {ref}: {e}")

        depth += 1

    # Save all fetched resources to JSON
    outfile = f"patient_{patient_id}_all_resources.json"
    with open(outfile, "w") as f:
        json.dump(list(resources.values()), f, indent=2)
    print(f"[INFO] 💾 Saved all fetched resources to {outfile}")

    # Upload in dependency order
    priority_order = ["Organization", "Practitioner", "RelatedPerson", "Patient"]
    sorted_resources = sorted(resources.values(),
                              key=lambda r: priority_order.index(r["resourceType"])
                              if r["resourceType"] in priority_order else len(priority_order))

    for res in sorted_resources:
        upload_to_gcp(gcp_session, gcp_base, res)

    print("[INFO] ✅ Migration complete.")

# ------------------------------
# Entrypoint
# ------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--patient_id", required=True)
    args = parser.parse_args()

    cfg = configparser.ConfigParser()
    cfg.read("/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini")
    migrate_patient(args.patient_id, cfg)

