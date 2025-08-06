import requests
import configparser
import argparse
import json
import re
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

# ------------------------------
# Azure Authentication
# ------------------------------
def get_access_token(tenant_id, client_id, client_secret, fhir_base_url):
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

# ------------------------------
# Azure FHIR
# ------------------------------
def get_patient_everything(fhir_base_url, patient_id, bearer_token):
    url = f"{fhir_base_url}/Patient/{patient_id}/$everything"
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/fhir+json"
    }
    print(f"[INFO] Fetching $everything for Patient {patient_id} from Azure...")
    resp = requests.get(url, headers=headers)
    resp.raise_for_status()
    print("[INFO] ✅ Data fetched from Azure.")
    return resp.json()

def fetch_missing_resource_from_azure(fhir_base_url, bearer_token, ref):
    url = f"{fhir_base_url}/{ref}"
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/fhir+json"
    }
    resp = requests.get(url, headers=headers)
    if resp.status_code == 200:
        print(f"[INFO] Fetched missing {ref} from Azure.")
        return resp.json()
    else:
        print(f"[WARN] Missing reference {ref} not found in Azure (status {resp.status_code})")
        return None

# ------------------------------
# Placeholder Creation
# ------------------------------
def create_placeholder_resource(rtype, rid, patient_id=None, from_patient_link=False):
    print(f"[PLACEHOLDER] Creating placeholder {rtype}/{rid}")
    if rtype == "RelatedPerson":
        placeholder = {
            "resourceType": rtype,
            "id": rid,
            "name": [{"text": "Unknown Related Person"}]
        }
        if patient_id and not from_patient_link:
            placeholder["patient"] = {"reference": f"Patient/{patient_id}"}
        return placeholder
    elif rtype == "Organization":
        return {
            "resourceType": rtype,
            "id": rid,
            "name": "Unknown Organization"
        }
    else:
        return {
            "resourceType": rtype,
            "id": rid
        }

def fetch_and_upload_missing_references(session, project_id, location, dataset_id, fhir_store_id,
                                        azure_base_url, azure_token, diagnostics,
                                        patient_resource=None):
    diagnostics = diagnostics.strip().replace('"', '')
    print(f"[DEBUG] Parsing diagnostics for missing refs: {diagnostics}")

    matches = re.findall(r'([A-Z][A-Za-z]+)/([A-Za-z0-9\-.]+)', diagnostics)
    print(f"[DEBUG] Found missing references: {matches}")

    for rtype, rid in matches:
        ref = f"{rtype}/{rid}"
        missing_res = fetch_missing_resource_from_azure(azure_base_url, azure_token, ref)
        if missing_res:
            upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, missing_res)
        else:
            from_patient_link = False
            patient_id = None
            if patient_resource and patient_resource.get("resourceType") == "Patient":
                patient_id = patient_resource.get("id")
                if any(
                    link.get("other", {}).get("reference") == ref
                    for link in patient_resource.get("link", [])
                ):
                    from_patient_link = True

            placeholder = create_placeholder_resource(
                rtype, rid, patient_id=patient_id, from_patient_link=from_patient_link
            )
            upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, placeholder)

# ------------------------------
# GCP FHIR
# ------------------------------
def get_gcp_session(service_account_path):
    credentials = service_account.Credentials.from_service_account_file(
        service_account_path,
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    return AuthorizedSession(credentials)

def gcp_resource_exists(session, project_id, location, dataset_id, fhir_store_id, resource_type, resource_id):
    url = f"https://healthcare.googleapis.com/v1/projects/{project_id}/locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir/{resource_type}/{resource_id}"
    resp = session.get(url)
    return resp.status_code == 200

def upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, resource):
    rtype = resource.get("resourceType")
    rid = resource.get("id")

    if not rtype or not rid:
        print("[WARN] Skipping resource with no type or ID.")
        return True, None

    if gcp_resource_exists(session, project_id, location, dataset_id, fhir_store_id, rtype, rid):
        print(f"[SKIP] {rtype}/{rid} already exists in GCP.")
        return True, None

    url = f"https://healthcare.googleapis.com/v1/projects/{project_id}/locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir/{rtype}/{rid}"
    resp = session.put(url, json=resource)

    if resp.status_code in (200, 201):
        print(f"[UPLOAD] ✅ {rtype}/{rid} uploaded.")
        return True, None
    else:
        try:
            err_json = resp.json()
            diagnostics = None
            if "issue" in err_json:
                diagnostics = err_json["issue"][0].get("diagnostics", "")
            print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code} - {json.dumps(err_json)}")
            return False, diagnostics
        except Exception:
            print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code} - {resp.text}")
            return False, None

# ------------------------------
# Upload Ordering
# ------------------------------
def sort_entries_for_dependencies(entries):
    priority = {
        "Organization": 1,
        "Practitioner": 1,
        "Location": 1,
        "Patient": 2
    }
    return sorted(entries, key=lambda e: priority.get(e["resource"]["resourceType"], 3))

# ------------------------------
# Main
# ------------------------------
def main():
    parser = argparse.ArgumentParser(description="Migrate Patient $everything from Azure FHIR to GCP FHIR store.")
    parser.add_argument("--patient_id", required=True, help="FHIR Patient ID in Azure")
    args = parser.parse_args()

    config = configparser.ConfigParser()
    config.read("/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini")

    tenant_id = config.get("azure", "tenant_id")
    client_id = config.get("azure", "client_id")
    client_secret = config.get("azure", "client_secret")
    azure_fhir_base_url = config.get("azure", "fhir_base_url")

    service_account_path = config.get("gcp", "service_account_path")
    project_id = config.get("gcp", "project_id")
    location = config.get("gcp", "location")
    dataset_id = config.get("gcp", "dataset_id")
    fhir_store_id = config.get("gcp", "fhir_store_id")

    bearer_token = get_access_token(tenant_id, client_id, client_secret, azure_fhir_base_url)
    bundle = get_patient_everything(azure_fhir_base_url, args.patient_id, bearer_token)

    with open(f"patient_{args.patient_id}_bundle.json", "w") as f:
        json.dump(bundle, f, indent=2)

    session = get_gcp_session(service_account_path)
    entries_sorted = sort_entries_for_dependencies(bundle.get("entry", []))
    retry_queue = []

    # First pass
    for entry in entries_sorted:
        resource = entry.get("resource")
        if resource:
            success, diagnostics = upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, resource)
            if not success:
                retry_queue.append((resource, diagnostics))

    # Retry pass
    if retry_queue:
        print(f"[INFO] Retrying {len(retry_queue)} failed uploads with dependency resolution...")
        remaining_failures = []
        for resource, diagnostics in retry_queue:
            if diagnostics:
                if "RelatedPerson/NoReference" in diagnostics and resource.get("resourceType") == "Patient":
                    print("[CLEANUP] Removing RelatedPerson/NoReference link from Patient before retry...")
                    original_links = resource.get("link", [])
                    resource["link"] = [
                        link for link in original_links
                        if link.get("other", {}).get("reference") != "RelatedPerson/NoReference"
                    ]
                else:
                    fetch_and_upload_missing_references(
                        session, project_id, location, dataset_id, fhir_store_id,
                        azure_fhir_base_url, bearer_token, diagnostics,
                        patient_resource=resource if resource.get("resourceType") == "Patient" else None
                    )
            else:
                print("[WARN] No diagnostics provided for failure — skipping dependency resolution")

            success, _ = upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, resource)
            if not success:
                remaining_failures.append(resource)

        if remaining_failures:
            print(f"[WARN] {len(remaining_failures)} resources still failed after retry.")
        else:
            print("[INFO] ✅ All previously failed uploads succeeded on retry.")

    print("[INFO] ✅ Migration complete.")

if __name__ == "__main__":
    main()

