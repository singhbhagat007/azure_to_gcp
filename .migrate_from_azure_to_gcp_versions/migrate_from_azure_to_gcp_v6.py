import requests
import configparser
import argparse
import json
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

# ------------------------------
# Azure Authentication
# ------------------------------
def get_access_token(tenant_id, client_id, client_secret, fhir_base_url):
    """Get Azure Bearer token."""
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
    """Fetch $everything bundle for a patient from Azure FHIR."""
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
    """Fetch a single missing referenced resource from Azure."""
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
def create_placeholder_resource(rtype, rid):
    """Create a minimal placeholder FHIR resource."""
    print(f"[PLACEHOLDER] Creating placeholder {rtype}/{rid}")
    if rtype == "RelatedPerson":
        return {
            "resourceType": rtype,
            "id": rid,
            "name": [{"text": "Unknown Related Person"}]
        }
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
                                        azure_base_url, azure_token, diagnostics):
    """Fetch or create placeholders for missing references and upload them to GCP."""
    missing_refs = diagnostics.split("target(s) not found:")[-1].strip()
    # Remove "(and X more)" if present
    missing_refs = missing_refs.split("(and")[0].strip()
    missing_list = [r.strip() for r in missing_refs.split(",") if "/" in r]

    for ref in missing_list:
        rtype, rid = ref.split("/")
        missing_res = fetch_missing_resource_from_azure(azure_base_url, azure_token, ref)
        if missing_res:
            upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, missing_res)
        else:
            placeholder = create_placeholder_resource(rtype, rid)
            upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, placeholder)

# ------------------------------
# GCP FHIR
# ------------------------------
def get_gcp_session(service_account_path):
    """Create an authorized GCP session."""
    credentials = service_account.Credentials.from_service_account_file(
        service_account_path,
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    return AuthorizedSession(credentials)

def gcp_resource_exists(session, project_id, location, dataset_id, fhir_store_id, resource_type, resource_id):
    """Check if a resource exists in GCP FHIR store."""
    url = f"https://healthcare.googleapis.com/v1/projects/{project_id}/locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir/{resource_type}/{resource_id}"
    resp = session.get(url)
    return resp.status_code == 200

def upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, resource):
    """Upload resource to GCP if not already present."""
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
    """Sort so supporting resources upload before dependent ones."""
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

    # Load config
    config = configparser.ConfigParser()
    config.read("/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini")

    # Azure config
    tenant_id = config.get("azure", "tenant_id")
    client_id = config.get("azure", "client_id")
    client_secret = config.get("azure", "client_secret")
    azure_fhir_base_url = config.get("azure", "fhir_base_url")

    # GCP config
    service_account_path = config.get("gcp", "service_account_path")
    project_id = config.get("gcp", "project_id")
    location = config.get("gcp", "location")
    dataset_id = config.get("gcp", "dataset_id")
    fhir_store_id = config.get("gcp", "fhir_store_id")

    # Step 1: Azure token
    bearer_token = get_access_token(tenant_id, client_id, client_secret, azure_fhir_base_url)

    # Step 2: Fetch bundle from Azure
    bundle = get_patient_everything(azure_fhir_base_url, args.patient_id, bearer_token)
    with open(f"patient_{args.patient_id}_bundle.json", "w") as f:
        json.dump(bundle, f, indent=2)

    # Step 3: GCP session
    session = get_gcp_session(service_account_path)

    # Step 4: Upload resources in order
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
            if diagnostics and "reference_not_found" in diagnostics:
                fetch_and_upload_missing_references(session, project_id, location, dataset_id, fhir_store_id,
                                                    azure_fhir_base_url, bearer_token, diagnostics)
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

