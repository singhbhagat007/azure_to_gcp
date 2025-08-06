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
        self.validation_fixes = defaultdict(int)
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
    
    def log_validation_fix(self, fix_type):
        self.validation_fixes[fix_type] += 1
    
    def print_summary(self):
        duration = time.time() - self.start_time
        print(f"\n{'='*60}")
        print(f"MIGRATION SUMMARY ({duration:.1f}s)")
        print(f"{'='*60}")
        
        print("\nResources Fetched:")
        for rtype, count in sorted(self.fetched.items()):
            print(f"  {rtype}: {count}")
        
        print("\nResources Uploaded:")
        total_uploaded = sum(self.uploaded.values())
        for rtype, count in sorted(self.uploaded.items()):
            print(f"  {rtype}: {count}")
        print(f"  TOTAL: {total_uploaded}")
        
        if self.validation_fixes:
            print("\nValidation Fixes Applied:")
            for fix_type, count in sorted(self.validation_fixes.items()):
                print(f"  {fix_type}: {count}")
                
            # Show most common fixes
            total_fixes = sum(self.validation_fixes.values())
            print(f"  TOTAL FIXES: {total_fixes}")
        
        if self.failed_fetches:
            print(f"\nFailed Fetches ({len(self.failed_fetches)}):")
            for ref in self.failed_fetches[:10]:  # Show first 10
                print(f"  {ref}")
            if len(self.failed_fetches) > 10:
                print(f"  ... and {len(self.failed_fetches) - 10} more")
        
        if self.failed_uploads:
            print(f"\nFailed Uploads ({len(self.failed_uploads)}):")
            failed_counts = defaultdict(int)
            for ref in self.failed_uploads:
                failed_counts[ref] += 1
            for rtype, count in sorted(failed_counts.items()):
                print(f"  {rtype}: {count}")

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

def initiate_bulk_export(fhir_base_url, patient_id, bearer_token):
    """Initiate a bulk export for a specific patient"""
    url = f"{fhir_base_url}/Patient/{patient_id}/$export"
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/fhir+json",
        "Prefer": "respond-async"
    }
    
    print(f"[INFO] Initiating bulk export for Patient {patient_id}...")
    resp = requests.post(url, headers=headers, timeout=60)
    
    if resp.status_code == 202:
        # Export initiated successfully
        status_url = resp.headers.get("Content-Location")
        if not status_url:
            raise Exception("Export initiated but no Content-Location header found")
        print(f"[INFO] ✅ Bulk export initiated. Status URL: {status_url}")
        return status_url
    else:
        raise Exception(f"Failed to initiate bulk export: {resp.status_code} - {resp.text}")

def poll_export_status(status_url, bearer_token, max_wait_minutes=30):
    """Poll the export status until completion"""
    headers = {"Authorization": f"Bearer {bearer_token}"}
    max_attempts = max_wait_minutes * 2  # Poll every 30 seconds
    
    print(f"[INFO] Polling export status (max wait: {max_wait_minutes} minutes)...")
    
    for attempt in range(max_attempts):
        try:
            resp = requests.get(status_url, headers=headers, timeout=30)
            
            if resp.status_code == 200:
                # Export completed
                result = resp.json()
                print("[INFO] ✅ Bulk export completed!")
                
                # Log export summary
                output_files = result.get("output", [])
                error_files = result.get("error", [])
                total_count = sum(f.get("count", 0) for f in output_files if isinstance(f.get("count"), int))
                
                print(f"[INFO] Export contains {len(output_files)} data files")
                if total_count > 0:
                    print(f"[INFO] Total resources in export: {total_count}")
                if error_files:
                    print(f"[WARN] Export has {len(error_files)} error files")
                
                return result
            elif resp.status_code == 202:
                # Still in progress
                elapsed_minutes = (attempt + 1) * 0.5
                if attempt % 4 == 0:  # Log every 2 minutes
                    print(f"[INFO] Export in progress... ({elapsed_minutes:.1f}/{max_wait_minutes} minutes)")
                
                # Check for progress info in headers
                x_progress = resp.headers.get("X-Progress")
                if x_progress:
                    print(f"[INFO] Progress: {x_progress}")
                    
                time.sleep(30)  # Wait 30 seconds before next poll
            else:
                error_text = resp.text[:500] if resp.text else "No error message"
                raise Exception(f"Export status check failed: {resp.status_code} - {error_text}")
                
        except requests.exceptions.RequestException as e:
            print(f"[WARN] Error polling status (attempt {attempt + 1}): {e}")
            time.sleep(30)
    
    raise Exception(f"Export did not complete within {max_wait_minutes} minutes. You may need to increase --export_wait_minutes")

def download_export_files(export_result, bearer_token):
    """Download and parse NDJSON files from bulk export"""
    headers = {"Authorization": f"Bearer {bearer_token}"}
    resources = {}
    
    output_files = export_result.get("output", [])
    error_files = export_result.get("error", [])
    
    if error_files:
        print(f"[WARN] Export completed with {len(error_files)} error files:")
        for error_file in error_files:
            print(f"  - {error_file.get('type', 'Unknown')}: {error_file.get('url', 'No URL')}")
    
    print(f"[INFO] Downloading {len(output_files)} export files...")
    
    for file_info in output_files:
        file_url = file_info.get("url")
        resource_type = file_info.get("type", "Unknown")
        file_count = file_info.get("count", "Unknown")
        
        if not file_url:
            print(f"[WARN] No URL found for {resource_type} file")
            continue
            
        print(f"[INFO] Downloading {resource_type} resources (expected: {file_count})...")
        
        try:
            resp = requests.get(file_url, headers=headers, timeout=120, stream=True)
            resp.raise_for_status()
            
            # Parse NDJSON (each line is a separate JSON object)
            count = 0
            for line_num, line in enumerate(resp.iter_lines(decode_unicode=True), 1):
                if line.strip():
                    try:
                        resource = json.loads(line)
                        if "resourceType" in resource and "id" in resource:
                            key = f"{resource['resourceType']}/{resource['id']}"
                            resources[key] = resource
                            count += 1
                        else:
                            print(f"[WARN] Invalid resource at line {line_num} in {resource_type} file")
                    except json.JSONDecodeError as e:
                        print(f"[WARN] Failed to parse JSON at line {line_num} in {resource_type} file: {e}")
            
            print(f"[INFO] ✅ Downloaded {count} {resource_type} resources")
            
        except requests.exceptions.RequestException as e:
            print(f"[ERROR] Failed to download {resource_type} file: {e}")
        except Exception as e:
            print(f"[ERROR] Unexpected error processing {resource_type} file: {e}")
    
    return resources

def fetch_patient_data_bulk_export(fhir_base_url, patient_id, bearer_token, max_wait_minutes=30):
    """Fetch patient data using bulk export operation"""
    try:
        # Step 1: Initiate bulk export
        status_url = initiate_bulk_export(fhir_base_url, patient_id, bearer_token)
        
        # Step 2: Poll until completion
        export_result = poll_export_status(status_url, bearer_token, max_wait_minutes)
        
        # Step 3: Download and parse files
        resources = download_export_files(export_result, bearer_token)
        
        print(f"[INFO] ✅ Bulk export completed. Retrieved {len(resources)} total resources.")
        return resources
        
    except Exception as e:
        print(f"[ERROR] Bulk export failed: {e}")
        raise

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

def fix_fhir_resource_validation(resource, stats=None):
    """Fix common FHIR validation issues for GCP"""
    if not isinstance(resource, dict):
        return
    
    rtype = resource.get("resourceType", "")
    rid = resource.get("id", "unknown")
    
    # Fix missing div in text elements
    if "text" in resource:
        text_elem = resource["text"]
        if isinstance(text_elem, dict):
            # If text exists but no div, create a minimal div
            if "div" not in text_elem or not text_elem["div"]:
                status = text_elem.get("status", "generated")
                # Create minimal narrative div
                resource_summary = f"{rtype}"
                if "id" in resource:
                    resource_summary += f"/{resource['id']}"
                text_elem["div"] = f'<div xmlns="http://www.w3.org/1999/xhtml">{resource_summary}</div>'
                text_elem["status"] = status
                if stats:
                    stats.log_validation_fix("added_missing_div")
                print(f"[FIX] Added missing div for {rtype}/{rid}")
    
    # Fix contained references - handle both cases:
    # 1. Resource has contained array with missing references
    # 2. Resource has contained references but no contained array (this case!)
    
    # First, find all contained references in the resource
    contained_refs = _find_contained_references(resource)
    
    if contained_refs:
        print(f"[DEBUG] {rtype}/{rid} has {len(contained_refs)} contained references: {[ref[:50]+'...' if len(ref) > 50 else ref for ref in list(contained_refs)[:3]]}")
        
        # Get contained resource IDs (if any)
        contained_ids = set()
        if "contained" in resource and isinstance(resource["contained"], list):
            for contained_resource in resource["contained"]:
                if isinstance(contained_resource, dict) and "id" in contained_resource:
                    contained_ids.add(contained_resource["id"])
            print(f"[DEBUG] {rtype}/{rid} has {len(contained_ids)} contained resources: {list(contained_ids)[:3]}")
        else:
            print(f"[DEBUG] {rtype}/{rid} has NO contained array but has contained references!")
        
        # Find broken references
        broken_refs = []
        for ref in contained_refs:
            ref_id = ref[1:]  # Remove the #
            if not contained_ids or ref_id not in contained_ids:
                broken_refs.append(ref)
        
        if broken_refs:
            print(f"[FIX] {rtype}/{rid} has {len(broken_refs)} broken contained references - removing them")
            for ref in broken_refs[:3]:  # Show first 3
                print(f"  - Removing: {ref}")
            if len(broken_refs) > 3:
                print(f"  - ... and {len(broken_refs) - 3} more")
            
            # Remove all broken contained references
            fixes = 0
            for ref in broken_refs:
                fixes += _remove_specific_contained_reference(resource, ref)
            
            if fixes > 0 and stats:
                stats.log_validation_fix("removed_broken_contained_refs")
                print(f"[FIX] Successfully removed {fixes} broken contained references from {rtype}/{rid}")
    
    # Remove empty or invalid references
    fixes = _clean_invalid_references(resource)
    if stats and fixes > 0:
        stats.log_validation_fix("cleaned_invalid_references")

def _find_contained_references(obj, refs=None):
    """Find all contained references (starting with #) in a resource"""
    if refs is None:
        refs = set()
        
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "reference" and isinstance(value, str) and value.startswith("#"):
                refs.add(value)
            elif isinstance(value, (dict, list)):
                _find_contained_references(value, refs)
    elif isinstance(obj, list):
        for item in obj:
            _find_contained_references(item, refs)
    
    return refs

def _remove_all_contained_references(obj):
    """Remove all contained references from a resource"""
    fixes = 0
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if key == "reference" and isinstance(value, str) and value.startswith("#"):
                del obj[key]
                print(f"[FIX] Removed contained reference: {value}")
                fixes += 1
            elif isinstance(value, (dict, list)):
                fixes += _remove_all_contained_references(value)
    elif isinstance(obj, list):
        for item in obj:
            fixes += _remove_all_contained_references(item)
    return fixes

def _fix_contained_references(obj, valid_contained_ids):
    """Fix contained references recursively with enhanced validation"""
    fixes = 0
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if key == "reference" and isinstance(value, str) and value.startswith("#"):
                ref_id = value[1:]  # Remove the #
                
                # Check if the reference ID exists in contained resources
                if not ref_id or ref_id not in valid_contained_ids:
                    # Remove the invalid contained reference
                    del obj[key]
                    print(f"[FIX] Removed invalid contained reference: {value}")
                    fixes += 1
                else:
                    print(f"[DEBUG] Valid contained reference found: {value}")
            elif isinstance(value, (dict, list)):
                fixes += _fix_contained_references(value, valid_contained_ids)
    elif isinstance(obj, list):
        for item in obj:
            fixes += _fix_contained_references(item, valid_contained_ids)
    return fixes

def _clean_invalid_references(obj):
    """Remove invalid or empty references"""
    fixes = 0
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if key == "reference" and isinstance(value, str):
                # Remove empty, whitespace-only, or clearly invalid references
                if not value.strip() or value in ["#", "/", "NoReference"]:
                    del obj[key]
                    print(f"[FIX] Removed invalid reference: '{value}'")
                    fixes += 1
            elif isinstance(value, (dict, list)):
                fixes += _clean_invalid_references(value)
    elif isinstance(obj, list):
        for item in obj:
            fixes += _clean_invalid_references(item)
    return fixes

def upload_to_gcp(session, fhir_base_url, resource, check_exists=True, max_retries=3, stats=None):
    rtype = resource.get("resourceType")
    rid = resource.get("id")
    if not rtype or not rid:
        print(f"[WARN] Resource missing type or ID: {resource}")
        return False
    
    # Check if resource already exists
    if check_exists and gcp_resource_exists(session, fhir_base_url, rtype, rid):
        print(f"[SKIP] {rtype}/{rid} already exists")
        return True
    
    # Fix validation issues before upload
    fix_fhir_resource_validation(resource, stats)
    
    url = f"{fhir_base_url}/{rtype}/{rid}"
    headers = {"Content-Type": "application/fhir+json"}
    
    # Retry logic for uploads
    for attempt in range(max_retries):
        try:
            resp = session.put(url, json=resource, headers=headers, timeout=30)
            if resp.status_code in (200, 201):
                print(f"[UPLOAD] ✅ {rtype}/{rid}")
                return True
            elif resp.status_code == 400:
                # Handle validation errors
                error_text = resp.text
                print(f"[ERROR] Validation error for {rtype}/{rid} (attempt {attempt + 1}/{max_retries})")
                
                if attempt < max_retries - 1:  # Not the last attempt
                    if "reference_not_found" in error_text:
                        print(f"[RETRY] Missing reference dependency, will retry after other uploads")
                        time.sleep(2 ** attempt)  # Exponential backoff
                        continue
                    elif "contained reference target doesn't exist" in error_text:
                        print(f"[FIX] Emergency fix: contained reference issue for {rtype}/{rid}")
                        # Extract the problematic reference from error message
                        import re
                        ref_match = re.search(r"contained reference target doesn't exist: (#\S+)", error_text)
                        if ref_match:
                            problem_ref = ref_match.group(1)
                            print(f"[FIX] Emergency removal of problematic contained reference: {problem_ref}")
                            
                            # Remove this specific contained reference
                            fixes = _remove_specific_contained_reference(resource, problem_ref)
                            if fixes > 0:
                                print(f"[FIX] Emergency fix successful: removed {fixes} instances of {problem_ref}")
                                if stats:
                                    stats.log_validation_fix("emergency_contained_ref_fix")
                            else:
                                print(f"[WARN] Could not find/remove {problem_ref}, removing all contained references")
                                all_fixes = _remove_all_contained_references(resource)
                                if stats and all_fixes > 0:
                                    stats.log_validation_fix("emergency_remove_all_contained_refs")
                        else:
                            # Remove all contained references as last resort
                            print(f"[FIX] Emergency: removing all contained references from {rtype}/{rid}")
                            all_fixes = _remove_all_contained_references(resource)
                            if stats and all_fixes > 0:
                                stats.log_validation_fix("emergency_remove_all_contained_refs")
                        time.sleep(1)
                        continue
                    elif "missing required field" in error_text and "div" in error_text:
                        print(f"[FIX] Attempting to fix text/div issue for {rtype}/{rid}")
                        # Force add text with div if missing entirely
                        if "text" not in resource:
                            resource["text"] = {
                                "status": "generated",
                                "div": f'<div xmlns="http://www.w3.org/1999/xhtml">Generated narrative for {rtype}/{rid}</div>'
                            }
                            if stats:
                                stats.log_validation_fix("added_missing_text_div")
                        elif "text" in resource and ("div" not in resource["text"] or not resource["text"]["div"]):
                            resource["text"]["div"] = f'<div xmlns="http://www.w3.org/1999/xhtml">Generated narrative for {rtype}/{rid}</div>'
                            resource["text"]["status"] = resource["text"].get("status", "generated")
                            if stats:
                                stats.log_validation_fix("fixed_text_div")
                        time.sleep(1)
                        continue
                
                # Log the full error on final attempt
                print(f"[ERROR] Final validation error: {error_text[:1000]}")
                return False
            else:
                print(f"[ERROR] Failed to upload {rtype}/{rid}: {resp.status_code}")
                if resp.text:
                    print(f"[ERROR] Response: {resp.text[:500]}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                return False
        except Exception as e:
            print(f"[ERROR] Exception uploading {rtype}/{rid} (attempt {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            return False
    
    return False

def _remove_specific_contained_reference(obj, target_ref):
    """Remove a specific contained reference from a resource"""
    fixes = 0
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if key == "reference" and value == target_ref:
                del obj[key]
                print(f"[FIX] Removed specific contained reference: {target_ref}")
                fixes += 1
            elif isinstance(value, (dict, list)):
                fixes += _remove_specific_contained_reference(value, target_ref)
    elif isinstance(obj, list):
        for item in obj:
            fixes += _remove_specific_contained_reference(item, target_ref)
    return fixes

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
def migrate_patient(patient_id, cfg, max_depth=DEFAULT_MAX_DEPTH, dry_run=False, check_exists=True, save_validation_report=False, use_bulk_export=False, export_wait_minutes=30):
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

    # Fetch patient data using chosen method
    if use_bulk_export:
        print(f"[INFO] Using bulk export ($export) for Patient {patient_id}...")
        try:
            resources = fetch_patient_data_bulk_export(azure_base, patient_id, azure_token, export_wait_minutes)
            
            # Update stats for bulk export
            for res in resources.values():
                stats.log_fetch(res["resourceType"])
                
        except Exception as e:
            print(f"[ERROR] Bulk export failed: {e}")
            print("[INFO] Falling back to $everything method...")
            use_bulk_export = False
    
    if not use_bulk_export:
        # Use traditional $everything method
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

        # Fetch extra resources (only needed for $everything method)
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

    # Skip dependency resolution for bulk export (should have everything)
    if not use_bulk_export and max_depth > 0:
        # Recursive dependency resolution (only for $everything method)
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
    elif use_bulk_export:
        print("[INFO] Skipping dependency resolution (bulk export should include all related resources)")

    # Save all fetched resources to JSON (before validation fixes)
    export_method = "bulk_export" if use_bulk_export else "everything"
    outfile = f"patient_{patient_id}_{export_method}_resources.json"
    with open(outfile, "w") as f:
        json.dump(list(resources.values()), f, indent=2)
    print(f"[INFO] 💾 Saved {len(resources)} resources to {outfile}")
    
    # Validate and fix all resources before upload
    print(f"[INFO] Validating and fixing {len(resources)} resources...")
    validation_summary = defaultdict(int)
    
    for resource in resources.values():
        rtype = resource.get("resourceType", "Unknown")
        rid = resource.get("id", "unknown")
        
        # Check for common issues
        if "text" in resource:
            text_elem = resource["text"]
            if isinstance(text_elem, dict) and ("div" not in text_elem or not text_elem["div"]):
                validation_summary["missing_div"] += 1
        
        # Check for contained references and resources
        contained_refs = _find_contained_references(resource)
        if contained_refs:
            validation_summary["has_contained_references"] += len(contained_refs)
            
            # Check if there are contained resources
            contained_ids = set()
            if "contained" in resource and isinstance(resource["contained"], list):
                for contained_resource in resource["contained"]:
                    if isinstance(contained_resource, dict) and "id" in contained_resource:
                        contained_ids.add(contained_resource["id"])
                validation_summary["has_contained_resources"] += len(contained_ids)
            else:
                # This is the problematic case: contained references but no contained resources
                validation_summary["orphaned_contained_refs"] += len(contained_refs)
                print(f"[WARN] {rtype}/{rid} has {len(contained_refs)} orphaned contained references (no contained array)")
            
            # Check for broken contained references
            if contained_ids:
                broken_refs = []
                for ref in contained_refs:
                    ref_id = ref[1:]  # Remove #
                    if ref_id not in contained_ids:
                        broken_refs.append(ref)
                
                if broken_refs:
                    validation_summary["broken_contained_refs"] += len(broken_refs)
                    print(f"[WARN] {rtype}/{rid} has {len(broken_refs)} broken contained references")
        
        # Count regular references
        refs = extract_references(resource)
        validation_summary["total_references"] += len(refs)
        
        # Apply fixes
        fix_fhir_resource_validation(resource, stats)
    
    if validation_summary:
        print("[INFO] Pre-upload validation summary:")
        for issue, count in sorted(validation_summary.items()):
            if count > 0:
                print(f"  {issue}: {count}")
    
    # Save cleaned resources after validation fixes
    cleaned_outfile = f"patient_{patient_id}_{export_method}_cleaned_resources.json"
    with open(cleaned_outfile, "w") as f:
        json.dump(list(resources.values()), f, indent=2)
    print(f"[INFO] 💾 Saved cleaned resources to {cleaned_outfile}")

    if dry_run:
        print("[INFO] 🚀 Dry run mode - skipping upload to GCP")
        stats.print_summary()
        return

    # Upload in dependency order with multiple passes for failed references
    print(f"[INFO] Starting upload of {len(resources)} resources to GCP...")
    priority_order = [
        "Organization", "Location", "Practitioner", "PractitionerRole", 
        "RelatedPerson", "Patient", "Account", "EpisodeOfCare", "Coverage"
    ]
    
    # Sort resources by dependency priority
    sorted_resources = sorted(resources.values(),
                              key=lambda r: (
                                  priority_order.index(r["resourceType"])
                                  if r["resourceType"] in priority_order 
                                  else len(priority_order),
                                  r["resourceType"],  # Secondary sort by type
                                  r.get("id", "")     # Tertiary sort by ID
                              ))

    # First pass: Upload high-priority resources
    upload_count = 0
    failed_resources = []
    
    print("[INFO] Pass 1: Uploading priority resources...")
    for res in sorted_resources:
        success = upload_to_gcp(gcp_session, gcp_base, res, check_exists, stats=stats)
        stats.log_upload(res["resourceType"], success)
        if success:
            upload_count += 1
        else:
            failed_resources.append(res)
    
    # Second pass: Retry failed resources (dependencies might now exist)
    if failed_resources:
        print(f"[INFO] Pass 2: Retrying {len(failed_resources)} failed resources...")
        retry_failed = []
        
        for res in failed_resources:
            success = upload_to_gcp(gcp_session, gcp_base, res, check_exists, max_retries=2, stats=stats)
            if success:
                upload_count += 1
                # Update stats (remove from failed, add to success)
                stats.log_upload(res["resourceType"], True)
            else:
                retry_failed.append(res)
        
        # Final pass: Last attempt for remaining failures
        if retry_failed:
            print(f"[INFO] Pass 3: Final attempt for {len(retry_failed)} remaining resources...")
            for res in retry_failed:
                success = upload_to_gcp(gcp_session, gcp_base, res, check_exists=False, max_retries=1, stats=stats)
                if success:
                    upload_count += 1

    print(f"[INFO] ✅ Migration complete. Uploaded {upload_count}/{len(resources)} resources.")
    
    # Save validation report if requested
    if save_validation_report:
        export_method = "bulk_export" if use_bulk_export else "everything"
        validation_report = {
            "patient_id": patient_id,
            "export_method": export_method,
            "migration_summary": {
                "total_resources": len(resources),
                "uploaded_successfully": upload_count,
                "failed_uploads": len(resources) - upload_count,
                "duration_seconds": time.time() - stats.start_time
            },
            "resource_counts": {
                "fetched": dict(stats.fetched),
                "uploaded": dict(stats.uploaded)
            },
            "validation_fixes": dict(stats.validation_fixes),
            "failed_fetches": stats.failed_fetches,
            "failed_uploads": stats.failed_uploads
        }
        
        report_file = f"patient_{patient_id}_{export_method}_validation_report.json"
        with open(report_file, "w") as f:
            json.dump(validation_report, f, indent=2)
        print(f"[INFO] 📊 Saved validation report to {report_file}")
    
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
    parser.add_argument("--use_bulk_export", action="store_true",
                       help="Use $export (bulk export) instead of $everything")
    parser.add_argument("--export_wait_minutes", type=int, default=30,
                       help="Maximum minutes to wait for bulk export completion (default: 30)")
    parser.add_argument("--save_validation_report", action="store_true",
                       help="Save detailed validation fixes report as JSON")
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
        print(f"[INFO] Export Method: {'Bulk Export ($export)' if args.use_bulk_export else 'Everything ($everything)'}")
        if args.use_bulk_export:
            print(f"[INFO] Export Wait Time: {args.export_wait_minutes} minutes")
        
        migrate_patient(
            args.patient_id, 
            cfg, 
            max_depth=args.max_depth if args.max_depth > 0 else float('inf'),
            dry_run=args.dry_run,
            check_exists=not args.no_check_exists,
            save_validation_report=args.save_validation_report,
            use_bulk_export=args.use_bulk_export,
            export_wait_minutes=args.export_wait_minutes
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
