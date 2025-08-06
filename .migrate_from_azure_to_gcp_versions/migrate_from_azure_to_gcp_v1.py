import requests
import configparser
import argparse
import json
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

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
        return

    if gcp_resource_exists(session, project_id, location, dataset_id, fhir_store_id, rtype, rid):
        print(f"[SKIP] {rtype}/{rid} already exists in GCP.")
        return

    url = f"https://healthcare.googleapis.com/v1/projects/{project_id}/locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir/{rtype}/{rid}"
    resp = session.put(url, json=resource)

    if resp.status_code in (200, 201):
        print(f"[UPLOAD] ✅ {rtype}/{rid} uploaded.")
    else:
        print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code} - {resp.text}")

def main():
    parser = argparse.ArgumentParser(description="Migrate Patient $everything from Azure FHIR to GCP FHIR store.")
    parser.add_argument("--patient_id", required=True, help="FHIR Patient ID in Azure")
    args = parser.parse_args()

    # === Load Config ===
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

    # === Step 1: Azure token ===
    bearer_token = get_access_token(tenant_id, client_id, client_secret, azure_fhir_base_url)

    # === Step 2: Fetch $everything from Azure ===
    bundle = get_patient_everything(azure_fhir_base_url, args.patient_id, bearer_token)

    # Save bundle locally (optional debug)
    with open(f"patient_{args.patient_id}_bundle.json", "w") as f:
        json.dump(bundle, f, indent=2)

    # === Step 3: GCP session ===
    session = get_gcp_session(service_account_path)

    # === Step 4: Upload resources to GCP ===
    entries = bundle.get("entry", [])
    print(f"[INFO] Found {len(entries)} resources in bundle.")
    for entry in entries:
        resource = entry.get("resource")
        if resource:
            upload_to_gcp(session, project_id, location, dataset_id, fhir_store_id, resource)

    print("[INFO] ✅ Migration complete.")

if __name__ == "__main__":
    main()

