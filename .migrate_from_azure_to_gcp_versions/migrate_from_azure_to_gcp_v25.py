#!/usr/bin/env python3
import requests
import configparser
import argparse
import json
import re
import time
from collections import deque, defaultdict
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

DEFAULT_MAX_DEPTH = 5
EXTRA_RESOURCE_TYPES = [
    "Task", "Coverage", "Condition", "MedicationRequest", "AllergyIntolerance",
    "Observation", "Procedure", "Immunization", "FamilyMemberHistory",
    "Encounter", "Appointment", "DiagnosticReport", "CarePlan", "Goal",
    "DeviceRequest", "ServiceRequest", "Specimen", "Media", "DocumentReference"
]

def validate_config(cfg):
    """Validate required configuration parameters"""
    required_azure = ["tenant_id", "client_id", "client_secret", "fhir_base_url"]
    required_gcp = ["service_account_path", "project_id", "location", "dataset_id", "fhir_store_id"]
    
    for param in required_azure:
        if not cfg.get("azure", param, fallback="").strip():
            raise ValueError(f"Missing required Azure config: {param}")
    
    for param in required_gcp:
        if not cfg.get("gcp", param, fallback="").strip():
            raise ValueError(f"Missing required GCP config: {param}")
    
    print("[INFO] ✅ Configuration validation passed")

class MigrationStats:
    def __init__(self):
        self.fetched = defaultdict(int)
        self.uploaded = defaultdict(int)
        self.failed_fetches = []
        self.failed_uploads = []
        self.start_time = time.time()
    
    def log_fetch(self, resource_type):
        self.fetched[resource_type] += 1
    
    def log_upload(self, resource_type, success=True):
        if success:
            self.uploaded[resource_type] += 1
        else:
            self.failed_uploads.append(resource_type)
    
    def log_failed_fetch(self, reference):
        self.failed_fetches.append(reference)
    
    def print_summary(self):
        duration = time.time() - self.start_time
        print(f"\n{'='*50}")
        print(f"MIGRATION SUMMARY ({duration:.1f}s)")
        print(f"{'='*50}")
        
        print("\nResources Fetched:")
        for rtype, count in sorted(self.fetched.items()):
            print(f"  {rtype}: {count}")
        
        print("\nResources Uploaded:")
        for rtype, count in sorted(self.uploaded.items()):
            print(f"  {rtype}: {count}")
        
        if self.failed_fetches:
            print(f"\nFailed Fetches ({len(self.failed_fetches)}):")
            for ref in self.failed_fetches[:10]:  # Show first 10
                print(f"  {ref}")
            if len(self.failed_fetches) > 10:
                print(f"  ... and {len(self.failed_fetches) - 10} more")
        
        if self.failed_uploads:
            print(f"\nFailed Uploads ({len(self.failed_uploads)}):")
            for ref in self.failed_uploads:
                print(f"  {ref}")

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

def fetch_from_azure(fhir_base_url, endpoint, bearer_token, retries=3):
    url = f"{fhir_base_url}/{endpoint}"
    headers = {"Authorization": f"Bearer {bearer_token}", "Accept": "application/fhir+json"}
    
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=headers, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.RequestException as e:
            if attempt == retries - 1:
                raise
            print(f"[WARN] Retry {attempt + 1}/{retries} for {endpoint}: {e}")
            time.sleep(2 ** attempt)  # Exponential backoff

# ------------------------------
# GCP Authentication & Healthcare API
# ------------------------------
def get_gcp_session(service_account_path):
    credentials = service_account.Credentials.from_service_account_file(
        service_account_path,
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    session = AuthorizedSession(credentials)
    print("[INFO] ✅ GCP service account authenticated.")
    return session

def build_gcp_fhir_url(project_id, location, dataset_id, fhir_store_id):
    """Build the correct GCP Healthcare API FHIR URL"""
    return f"https://healthcare.googleapis.com/v1/projects/{project_id}/locations/{location}/datasets/{dataset_id}/fhirStores/{fhir_store_id}/fhir"

def test_gcp_connection(session, fhir_base_url):
    """Test if we can connect to the GCP FHIR store"""
    try:
        # Try to get the capability statement
        resp = session.get(f"{fhir_base_url}/metadata", timeout=15)
        if resp.status_code == 200:
            capability = resp.json()
            if capability.get("resourceType") == "CapabilityStatement":
                print(f"[INFO] ✅ GCP FHIR Store connection successful")
                print(f"[INFO] FHIR Version: {capability.get('fhirVersion', 'Unknown')}")
                return True
            else:
                print(f"[WARN] Unexpected response format from GCP FHIR Store")
                return False
        else:
            print(f"[ERROR] GCP FHIR Store returned {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        print(f"[ERROR] Could not connect to GCP FHIR Store: {e}")
        return False

def gcp_resource_exists(session, fhir_base_url, resource_type, resource_id):
    url = f"{fhir_base_url}/{resource_type}/{resource_id}"
    try:
        resp = session.get(url, timeout=10)
        return resp.status_code == 200
    except Exception as e:
        print(f"[DEBUG] Error checking if {resource_type}/{resource_id} exists: {e}")
        return False

def upload_to_gcp(session, fhir_base_url, resource, check_exists=True):
    rtype = resource.get("resourceType")
    rid = resource.get("id")
    if not rtype or not rid:
        print(f"[WARN] Resource missing type or ID: {resource}")
        return False
    
    # Check if resource already exists
    if check_exists and gcp_resource_exists(session, fhir_base_url, rtype, rid):
        print(f"[SKIP] {rtype}/{rid} already exists")
        return True
    
    url = f"{fhir_base_url}/{rtype}/{rid}"
    headers = {"Content-Type": "application/fhir+json"}
    
    try:
        resp = session.put(url, json=resource, headers=headers, timeout=30)
        if resp.status_code in (200, 201):
            print(f"[UPLOAD] ✅ {rtype}/{rid}")
            return True
        else:
            print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code}")
            if resp.text:
                print(f"[ERROR] Response: {resp.text[:500]}")
            return False
    except Exception as e:
        print(f"[ERROR] Exception uploading {rtype}/{rid}: {e}")
        return False

# ------------------------------
# Reference Handling
# ------------------------------
def clean_broken_references(resource):
    """Remove or clean broken references like '/NoReference'"""
    if isinstance(resource, dict):
        for key, value in list(resource.items()):
            if key == "reference" and isinstance(value, str):
                if value.endswith("/NoReference") or not value.strip():
                    del resource[key]  # Remove the reference entirely
                elif value.startswith("/"):
                    # Handle malformed references starting with /
                    resource[key] = value.lstrip("/")
            elif isinstance(value, (dict, list)):
                clean_broken_references(value)
    elif isinstance(resource, list):
        for item in resource:
            clean_broken_references(item)

def extract_references(resource):
    """Extract all valid FHIR references from a resource"""
    refs = set()
    if isinstance(resource, dict):
        for key, value in resource.items():
            if key == "reference" and isinstance(value, str) and "/" in value:
                # Skip broken references
                if not (value.endswith("/NoReference") or 
                       value.startswith("http") or  # External references
                       not value.strip()):
                    refs.add(value)
            elif isinstance(value, (dict, list)):
                refs.update(extract_references(value))
    elif isinstance(resource, list):
        for item in resource:
            refs.update(extract_references(item))
    return refs

def normalize_reference(ref):
    """Normalize reference format (ResourceType/ID)"""
    if "/" in ref:
        parts = ref.split("/")
        if len(parts) >= 2:
            return f"{parts[-2]}/{parts[-1]}"
    return ref

# ------------------------------
# Main Migration
# ------------------------------
def migrate_patient(patient_id, cfg, max_depth=DEFAULT_MAX_DEPTH, dry_run=False, check_exists=True):
    stats = MigrationStats()
    
    # Auth
    azure_token = get_azure_token(cfg["azure"]["tenant_id"], cfg["azure"]["client_id"],
                                  cfg["azure"]["client_secret"], cfg["azure"]["fhir_base_url"])
    gcp_session = get_gcp_session(cfg["gcp"]["service_account_path"])

    azure_base = cfg["azure"]["fhir_base_url"]
    
    # Build GCP Healthcare API FHIR URL
    gcp_base = build_gcp_fhir_url(
        cfg["gcp"]["project_id"],
        cfg["gcp"]["location"], 
        cfg["gcp"]["dataset_id"],
        cfg["gcp"]["fhir_store_id"]
    )
    print(f"[INFO] GCP FHIR Store URL: {gcp_base}")
    
    # Test GCP connection
    if not test_gcp_connection(gcp_session, gcp_base):
        print("[ERROR] Could not establish connection to GCP FHIR Store.")
        print("[ERROR] Please check your credentials and configuration.")
        if not dry_run:
            return
        else:
            print("[INFO] Continuing with dry run despite connection issues...")

    # Fetch $everything
    print(f"[INFO] Fetching $everything for Patient {patient_id}...")
    try:
        bundle = fetch_from_azure(azure_base, f"Patient/{patient_id}/$everything", azure_token)
        resources = {}
        for entry in bundle.get("entry", []):
            if "resource" in entry:
                res = entry["resource"]
                key = f"{res['resourceType']}/{res['id']}"
                resources[key] = res
                stats.log_fetch(res["resourceType"])
        print(f"[INFO] ✅ Fetched {len(resources)} resources from $everything")
    except Exception as e:
        print(f"[ERROR] Failed to fetch $everything: {e}")
        return

    # Fetch extra resources
    for rtype in EXTRA_RESOURCE_TYPES:
        print(f"[INFO] Fetching {rtype} for Patient {patient_id}...")
        try:
            extra_bundle = fetch_from_azure(azure_base, f"{rtype}?patient={patient_id}", azure_token)
            count = 0
            for entry in extra_bundle.get("entry", []):
                if "resource" in entry:
                    res = entry["resource"]
                    key = f"{res['resourceType']}/{res['id']}"
                    if key not in resources:  # Avoid duplicates
                        resources[key] = res
                        stats.log_fetch(res["resourceType"])
                        count += 1
            if count > 0:
                print(f"[INFO] ✅ Added {count} new {rtype} resources")
        except Exception as e:
            print(f"[WARN] Failed to fetch {rtype}: {e}")

    # Recursive dependency resolution
    print(f"[INFO] Starting dependency resolution (max depth: {max_depth})...")
    depth = 0
    processed_refs = set()
    
    while depth < max_depth:
        print(f"[INFO] Resolving dependencies at depth {depth}...")
        new_refs = set()
        
        # Collect all references from current resources
        for res in resources.values():
            clean_broken_references(res)
            refs = extract_references(res)
            for ref in refs:
                normalized_ref = normalize_reference(ref)
                if normalized_ref not in resources and normalized_ref not in processed_refs:
                    new_refs.add(normalized_ref)

        if not new_refs:
            print(f"[INFO] No new references found at depth {depth}. Stopping.")
            break

        print(f"[INFO] Found {len(new_refs)} new references to fetch")
        
        # Fetch new references
        for ref in new_refs:
            processed_refs.add(ref)
            try:
                fetched = fetch_from_azure(azure_base, ref, azure_token)
                if "resourceType" in fetched and "id" in fetched:
                    key = f"{fetched['resourceType']}/{fetched['id']}"
                    resources[key] = fetched
                    stats.log_fetch(fetched["resourceType"])
                    print(f"[FETCH] ✅ Added {key}")
                else:
                    print(f"[WARN] Invalid resource structure for {ref}")
            except requests.HTTPError as e:
                if e.response.status_code == 404:
                    print(f"[WARN] Resource not found: {ref}")
                else:
                    print(f"[WARN] Could not fetch {ref}: {e}")
                stats.log_failed_fetch(ref)
            except Exception as e:
                print(f"[ERROR] Exception fetching {ref}: {e}")
                stats.log_failed_fetch(ref)

        depth += 1

    # Save all fetched resources to JSON
    outfile = f"patient_{patient_id}_all_resources.json"
    with open(outfile, "w") as f:
        json.dump(list(resources.values()), f, indent=2)
    print(f"[INFO] 💾 Saved {len(resources)} resources to {outfile}")

    if dry_run:
        print("[INFO] 🚀 Dry run mode - skipping upload to GCP")
        stats.print_summary()
        return

    # Upload in dependency order
    print(f"[INFO] Starting upload of {len(resources)} resources to GCP...")
    priority_order = [
        "Organization", "Location", "Practitioner", "PractitionerRole", 
        "RelatedPerson", "Patient", "Account", "EpisodeOfCare"
    ]
    
    sorted_resources = sorted(resources.values(),
                              key=lambda r: (
                                  priority_order.index(r["resourceType"])
                                  if r["resourceType"] in priority_order 
                                  else len(priority_order),
                                  r["resourceType"],  # Secondary sort by type
                                  r.get("id", "")     # Tertiary sort by ID
                              ))

    upload_count = 0
    for res in sorted_resources:
        success = upload_to_gcp(gcp_session, gcp_base, res, check_exists)
        stats.log_upload(res["resourceType"], success)
        if success:
            upload_count += 1

    print(f"[INFO] ✅ Migration complete. Uploaded {upload_count}/{len(resources)} resources.")
    stats.print_summary()

# ------------------------------
# Entrypoint
# ------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migrate FHIR patient data from Azure to GCP")
    parser.add_argument("--patient_id", required=True, help="Patient ID to migrate")
    parser.add_argument("--max_depth", type=int, default=DEFAULT_MAX_DEPTH, 
                       help=f"Maximum depth for recursive dependency resolution (default: {DEFAULT_MAX_DEPTH})")
    parser.add_argument("--dry_run", action="store_true", 
                       help="Fetch resources but don't upload to GCP")
    parser.add_argument("--no_check_exists", action="store_true",
                       help="Don't check if resources already exist in GCP before uploading")
    parser.add_argument("--config", default="/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini",
                       help="Path to configuration file")
    args = parser.parse_args()

    try:
        cfg = configparser.ConfigParser()
        cfg.read(args.config)
        
        # Validate configuration
        validate_config(cfg)
        
        # Print configuration (without secrets)
        print(f"[INFO] Using config file: {args.config}")
        print(f"[INFO] Azure FHIR URL: {cfg['azure']['fhir_base_url']}")
        print(f"[INFO] GCP Project: {cfg['gcp']['project_id']}")
        print(f"[INFO] GCP Dataset: {cfg['gcp']['dataset_id']}")
        print(f"[INFO] GCP FHIR Store: {cfg['gcp']['fhir_store_id']}")
        
        migrate_patient(
            args.patient_id, 
            cfg, 
            max_depth=args.max_depth if args.max_depth > 0 else float('inf'),
            dry_run=args.dry_run,
            check_exists=not args.no_check_exists
        )
        
    except FileNotFoundError:
        print(f"[ERROR] Configuration file not found: {args.config}")
        print("[ERROR] Please ensure the config file exists and is accessible.")
    except ValueError as e:
        print(f"[ERROR] Configuration error: {e}")
        print("[ERROR] Please check your configuration file has all required parameters.")
    except Exception as e:
        print(f"[ERROR] Migration failed: {e}")
        raise
