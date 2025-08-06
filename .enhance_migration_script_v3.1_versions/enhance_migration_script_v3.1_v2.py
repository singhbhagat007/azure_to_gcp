#!/usr/bin/env python3
"""
Azure to GCP FHIR Migration - Phase 3.1: Enhanced Migration Script

This script implements the complete migration strategy with:
- System-wide resource discovery
- Resource-type specific migration
- Comprehensive progress tracking
- Enhanced error handling and retry logic

Based on Phase 1 discovery and Phase 2 planning results.
"""

import requests
import configparser
import argparse
import json
import time
import threading
import queue
import sqlite3
import os
from datetime import datetime, timedelta
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple
import pandas as pd

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

@dataclass
class MigrationProgress:
    resource_type: str
    total_count: int = 0
    migrated_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    current_batch: int = 0
    total_batches: int = 0
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    status: str = "pending"  # pending, running, completed, failed
    error_message: str = ""

@dataclass
class ResourceBatch:
    resource_type: str
    batch_number: int
    resources: List[dict]
    priority: int = 5
    retry_count: int = 0
    last_error: str = ""

class ProgressTracker:
    def __init__(self, db_path="migration_progress.db"):
        self.db_path = db_path
        self.lock = threading.Lock()
        self.init_database()
        
    def init_database(self):
        """Initialize SQLite database for progress tracking"""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS migration_progress (
                    resource_type TEXT PRIMARY KEY,
                    total_count INTEGER,
                    migrated_count INTEGER,
                    failed_count INTEGER,
                    skipped_count INTEGER,
                    current_batch INTEGER,
                    total_batches INTEGER,
                    start_time TEXT,
                    end_time TEXT,
                    status TEXT,
                    error_message TEXT,
                    updated_at TEXT
                )
            """)
            
            conn.execute("""
                CREATE TABLE IF NOT EXISTS migration_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    resource_type TEXT,
                    resource_id TEXT,
                    action TEXT,
                    status TEXT,
                    error_message TEXT,
                    retry_count INTEGER
                )
            """)
            
            conn.execute("""
                CREATE TABLE IF NOT EXISTS validation_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    validation_type TEXT,
                    resource_type TEXT,
                    passed INTEGER,
                    failed INTEGER,
                    details TEXT
                )
            """)
    
    def update_progress(self, progress: MigrationProgress):
        """Update progress in database"""
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO migration_progress 
                    (resource_type, total_count, migrated_count, failed_count, 
                     skipped_count, current_batch, total_batches, start_time, 
                     end_time, status, error_message, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    progress.resource_type, progress.total_count, progress.migrated_count,
                    progress.failed_count, progress.skipped_count, progress.current_batch,
                    progress.total_batches, 
                    progress.start_time.isoformat() if progress.start_time else None,
                    progress.end_time.isoformat() if progress.end_time else None,
                    progress.status, progress.error_message, datetime.now().isoformat()
                ))
    
    def log_resource_action(self, resource_type: str, resource_id: str, 
                           action: str, status: str, error_message: str = "", retry_count: int = 0):
        """Log individual resource actions"""
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("""
                    INSERT INTO migration_log 
                    (timestamp, resource_type, resource_id, action, status, error_message, retry_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    datetime.now().isoformat(), resource_type, resource_id,
                    action, status, error_message, retry_count
                ))
    
    def get_overall_progress(self) -> Dict:
        """Get overall migration progress"""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("""
                SELECT 
                    COUNT(*) as total_types,
                    SUM(total_count) as total_resources,
                    SUM(migrated_count) as migrated_resources,
                    SUM(failed_count) as failed_resources,
                    SUM(skipped_count) as skipped_resources,
                    COUNT(CASE WHEN status = 'completed' THEN 1 END) as completed_types,
                    COUNT(CASE WHEN status = 'failed' THEN 1 END) as failed_types,
                    COUNT(CASE WHEN status = 'running' THEN 1 END) as running_types
                FROM migration_progress
            """)
            
            row = cursor.fetchone()
            return {
                'total_types': row[0] or 0,
                'total_resources': row[1] or 0,
                'migrated_resources': row[2] or 0,
                'failed_resources': row[3] or 0,
                'skipped_resources': row[4] or 0,
                'completed_types': row[5] or 0,
                'failed_types': row[6] or 0,
                'running_types': row[7] or 0
            }

class EnhancedMigrationEngine:
    def __init__(self, config_file: str, migration_plan_file: str = "migration_plan.json"):
        self.cfg = configparser.ConfigParser()
        self.cfg.read(config_file)
        
        # Load migration plan from Phase 2
        self.migration_plan = self.load_migration_plan(migration_plan_file)
        
        # Initialize components
        self.progress_tracker = ProgressTracker()
        self.azure_token = None
        self.gcp_session = None
        
        # Migration state
        self.resource_queue = queue.PriorityQueue()
        self.failed_batches = []
        self.validation_issues = defaultdict(list)
        
        # Statistics
        self.stats = {
            'start_time': None,
            'end_time': None,
            'total_resources_processed': 0,
            'successful_migrations': 0,
            'failed_migrations': 0,
            'validation_fixes_applied': defaultdict(int)
        }
    
    def load_migration_plan(self, migration_plan_file: str) -> Dict:
        """Load migration plan from Phase 2"""
        try:
            with open(migration_plan_file, 'r') as f:
                plan = json.load(f)
                print(f"[INFO] 📋 Loaded migration plan: {plan['migration_plan']['recommended_approach']}")
                return plan['migration_plan']
        except FileNotFoundError:
            print(f"[WARN] Migration plan not found: {migration_plan_file}")
            print("[INFO] Using default migration strategy")
            return self.create_default_plan()
    
    def create_default_plan(self) -> Dict:
        """Create default migration plan if Phase 2 plan not available"""
        return {
            'recommended_approach': 'Resource-Type Segmented',
            'migration_groups': [
                {
                    'group_name': 'Foundation Data',
                    'priority': 1,
                    'resources': [
                        {'resource_type': 'Organization', 'count': 0},
                        {'resource_type': 'Practitioner', 'count': 0},
                        {'resource_type': 'Location', 'count': 0}
                    ],
                    'parallel_processing': False,
                    'batch_size': 50
                },
                {
                    'group_name': 'Patient Data', 
                    'priority': 3,
                    'resources': [{'resource_type': 'Patient', 'count': 0}],
                    'parallel_processing': True,
                    'batch_size': 100
                }
            ],
            'batch_recommendations': {},
            'high_volume_strategies': {}
        }

    # =============================================================================
    # Authentication & API Management
    # =============================================================================
    def get_azure_token(self):
        """Get Azure authentication token with refresh capability"""
        token_url = f"https://login.microsoftonline.com/{self.cfg['azure']['tenant_id']}/oauth2/v2.0/token"
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.cfg['azure']['client_id'],
            "client_secret": self.cfg['azure']['client_secret'],
            "scope": f"{self.cfg['azure']['fhir_base_url']}/.default"
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        
        print("[INFO] 🔐 Authenticating with Azure...")
        resp = requests.post(token_url, data=payload, headers=headers)
        resp.raise_for_status()
        
        token_data = resp.json()
        self.azure_token = token_data["access_token"]
        self.azure_token_expires = datetime.now() + timedelta(seconds=token_data.get("expires_in", 3600))
        
        print("[INFO] ✅ Azure authentication successful")
    
    def get_gcp_session(self):
        """Get GCP authenticated session"""
        credentials = service_account.Credentials.from_service_account_file(
            self.cfg['gcp']['service_account_path'],
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        self.gcp_session = AuthorizedSession(credentials)
        print("[INFO] ✅ GCP authentication successful")
    
    def refresh_azure_token_if_needed(self):
        """Refresh Azure token if approaching expiration"""
        if not self.azure_token or datetime.now() >= self.azure_token_expires - timedelta(minutes=5):
            self.get_azure_token()
    
    def azure_request(self, endpoint: str, method: str = "GET", data: dict = None, 
                     timeout: int = 30, max_retries: int = 3) -> requests.Response:
        """Make authenticated request to Azure with retry logic"""
        self.refresh_azure_token_if_needed()
        
        url = f"{self.cfg['azure']['fhir_base_url']}/{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.azure_token}",
            "Accept": "application/fhir+json"
        }
        
        if method == "POST":
            headers["Prefer"] = "respond-async"
        
        for attempt in range(max_retries):
            try:
                if method == "GET":
                    resp = requests.get(url, headers=headers, timeout=timeout)
                elif method == "POST":
                    resp = requests.post(url, headers=headers, json=data, timeout=timeout)
                
                # Handle rate limiting
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get('Retry-After', 60))
                    print(f"[WARN] Rate limited. Waiting {retry_after} seconds...")
                    time.sleep(retry_after)
                    continue
                
                resp.raise_for_status()
                return resp
                
            except requests.exceptions.RequestException as e:
                if attempt == max_retries - 1:
                    raise
                wait_time = (2 ** attempt) + (attempt * 0.1)  # Exponential backoff with jitter
                print(f"[WARN] Request failed (attempt {attempt + 1}/{max_retries}): {e}")
                print(f"[WARN] Retrying in {wait_time:.1f} seconds...")
                time.sleep(wait_time)

    def gcp_request(self, endpoint: str, method: str = "GET", data: dict = None,
                   timeout: int = 30, max_retries: int = 3) -> requests.Response:
        """Make authenticated request to GCP with retry logic"""
        gcp_base = f"https://healthcare.googleapis.com/v1/projects/{self.cfg['gcp']['project_id']}/locations/{self.cfg['gcp']['location']}/datasets/{self.cfg['gcp']['dataset_id']}/fhirStores/{self.cfg['gcp']['fhir_store_id']}/fhir"
        
        url = f"{gcp_base}/{endpoint}"
        headers = {"Content-Type": "application/fhir+json"}
        
        for attempt in range(max_retries):
            try:
                if method == "GET":
                    resp = self.gcp_session.get(url, timeout=timeout)
                elif method == "PUT":
                    resp = self.gcp_session.put(url, json=data, headers=headers, timeout=timeout)
                elif method == "POST":
                    resp = self.gcp_session.post(url, json=data, headers=headers, timeout=timeout)
                elif method == "DELETE":
                    resp = self.gcp_session.delete(url, timeout=timeout)
                
                # Handle rate limiting
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get('Retry-After', 60))
                    print(f"[WARN] GCP rate limited. Waiting {retry_after} seconds...")
                    time.sleep(retry_after)
                    continue
                
                return resp
                
            except Exception as e:
                if attempt == max_retries - 1:
                    raise
                wait_time = (2 ** attempt) + (attempt * 0.1)
                print(f"[WARN] GCP request failed (attempt {attempt + 1}/{max_retries}): {e}")
                time.sleep(wait_time)

    # =============================================================================
    # System-Wide Resource Discovery
    # =============================================================================
    def discover_all_resources(self) -> Dict[str, int]:
        """Discover all resources across the Azure FHIR server"""
        print("\n" + "="*60)
        print("🔍 SYSTEM-WIDE RESOURCE DISCOVERY")
        print("="*60)
        
        # Get capability statement to find supported resource types
        print("[INFO] 📋 Getting Azure capability statement...")
        capability_resp = self.azure_request("metadata")
        capability_stmt = capability_resp.json()
        
        supported_resources = []
        for rest in capability_stmt.get("rest", []):
            for resource in rest.get("resource", []):
                resource_type = resource.get("type")
                if resource_type:
                    supported_resources.append(resource_type)
        
        print(f"[INFO] 📊 Found {len(supported_resources)} supported resource types")
        
        # Count resources for each type
        resource_counts = {}
        total_resources = 0
        
        print("[INFO] 🔢 Counting resources by type...")
        for resource_type in supported_resources:
            try:
                count_resp = self.azure_request(f"{resource_type}?_summary=count")
                count_data = count_resp.json()
                
                if count_data.get("resourceType") == "Bundle":
                    count = count_data.get("total", 0)
                else:
                    # Fallback method
                    bundle_resp = self.azure_request(f"{resource_type}?_count=1")
                    bundle_data = bundle_resp.json()
                    count = bundle_data.get("total", 0)
                
                resource_counts[resource_type] = count
                total_resources += count
                
                if count > 0:
                    print(f"[INFO] ✅ {resource_type}: {count:,} resources")
                
                time.sleep(0.1)  # Rate limiting
                
            except Exception as e:
                print(f"[WARN] Could not count {resource_type}: {e}")
                resource_counts[resource_type] = 0
        
        print(f"\n[INFO] 📈 Discovery complete: {total_resources:,} total resources across {len([rt for rt, count in resource_counts.items() if count > 0])} types")
        
        # Save discovery results
        discovery_results = {
            'timestamp': datetime.now().isoformat(),
            'total_resources': total_resources,
            'resource_counts': resource_counts,
            'supported_resource_types': supported_resources
        }
        
        with open('current_resource_discovery.json', 'w') as f:
            json.dump(discovery_results, f, indent=2)
        
        return resource_counts

    # =============================================================================
    # Enhanced Resource Migration
    # =============================================================================
    def migrate_resource_type(self, resource_type: str, batch_size: int = 100, 
                             parallel_threads: int = 1) -> MigrationProgress:
        """Migrate all resources of a specific type"""
        progress = MigrationProgress(
            resource_type=resource_type,
            start_time=datetime.now(),
            status="running"
        )
        
        try:
            # Get total count
            print(f"\n[INFO] 🚀 Starting migration of {resource_type}")
            count_resp = self.azure_request(f"{resource_type}?_summary=count")
            count_data = count_resp.json()
            total_count = count_data.get("total", 0)
            
            if total_count == 0:
                print(f"[INFO] ⏭️ Skipping {resource_type} - no resources found")
                progress.status = "completed"
                progress.end_time = datetime.now()
                self.progress_tracker.update_progress(progress)
                return progress
            
            progress.total_count = total_count
            progress.total_batches = (total_count + batch_size - 1) // batch_size
            print(f"[INFO] 📊 {resource_type}: {total_count:,} resources in {progress.total_batches} batches")
            
            # Process in batches
            migrated_count = 0
            failed_count = 0
            
            for batch_num in range(progress.total_batches):
                progress.current_batch = batch_num + 1
                
                # Fetch batch from Azure
                skip_count = batch_num * batch_size
                batch_resp = self.azure_request(f"{resource_type}?_count={batch_size}&_skip={skip_count}")
                batch_data = batch_resp.json()
                
                if "entry" not in batch_data:
                    print(f"[WARN] No entries in batch {batch_num + 1} for {resource_type}")
                    continue
                
                resources = [entry["resource"] for entry in batch_data["entry"] if "resource" in entry]
                
                if not resources:
                    continue
                
                print(f"[INFO] 📦 Processing batch {batch_num + 1}/{progress.total_batches} ({len(resources)} resources)")
                
                # Migrate batch (with parallel processing if specified)
                if parallel_threads > 1:
                    batch_results = self.migrate_batch_parallel(resources, parallel_threads)
                else:
                    batch_results = self.migrate_batch_sequential(resources)
                
                # Update progress
                batch_migrated = sum(1 for success in batch_results if success)
                batch_failed = len(batch_results) - batch_migrated
                
                migrated_count += batch_migrated
                failed_count += batch_failed
                
                progress.migrated_count = migrated_count
                progress.failed_count = failed_count
                
                # Update progress in database
                self.progress_tracker.update_progress(progress)
                
                # Progress report
                completion_pct = ((batch_num + 1) / progress.total_batches) * 100
                print(f"[INFO] 📈 {resource_type} progress: {completion_pct:.1f}% ({migrated_count:,}/{total_count:,} migrated, {failed_count} failed)")
                
                # Rate limiting between batches
                time.sleep(0.5)
            
            # Finalize progress
            progress.status = "completed" if failed_count == 0 else "partial"
            progress.end_time = datetime.now()
            
            duration = (progress.end_time - progress.start_time).total_seconds()
            print(f"[INFO] ✅ {resource_type} migration completed in {duration:.1f}s")
            print(f"[INFO] 📊 Results: {migrated_count:,} migrated, {failed_count} failed")
            
        except Exception as e:
            progress.status = "failed"
            progress.error_message = str(e)
            progress.end_time = datetime.now()
            print(f"[ERROR] ❌ {resource_type} migration failed: {e}")
        
        self.progress_tracker.update_progress(progress)
        return progress

    def migrate_batch_sequential(self, resources: List[dict]) -> List[bool]:
        """Migrate a batch of resources sequentially"""
        results = []
        
        for resource in resources:
            try:
                success = self.migrate_single_resource(resource)
                results.append(success)
                
                if success:
                    self.progress_tracker.log_resource_action(
                        resource["resourceType"], resource["id"], 
                        "migrate", "success"
                    )
                else:
                    self.progress_tracker.log_resource_action(
                        resource["resourceType"], resource["id"], 
                        "migrate", "failed"
                    )
                    
            except Exception as e:
                results.append(False)
                self.progress_tracker.log_resource_action(
                    resource.get("resourceType", "Unknown"), 
                    resource.get("id", "Unknown"), 
                    "migrate", "error", str(e)
                )
        
        return results

    def migrate_batch_parallel(self, resources: List[dict], num_threads: int) -> List[bool]:
        """Migrate a batch of resources in parallel"""
        results = []
        
        with ThreadPoolExecutor(max_workers=num_threads) as executor:
            # Submit all migration tasks
            future_to_resource = {
                executor.submit(self.migrate_single_resource, resource): resource 
                for resource in resources
            }
            
            # Collect results
            for future in as_completed(future_to_resource):
                resource = future_to_resource[future]
                
                try:
                    success = future.result()
                    results.append(success)
                    
                    status = "success" if success else "failed"
                    self.progress_tracker.log_resource_action(
                        resource["resourceType"], resource["id"], 
                        "migrate", status
                    )
                    
                except Exception as e:
                    results.append(False)
                    self.progress_tracker.log_resource_action(
                        resource.get("resourceType", "Unknown"), 
                        resource.get("id", "Unknown"), 
                        "migrate", "error", str(e)
                    )
        
        return results

    def migrate_single_resource(self, resource: dict, max_retries: int = 3) -> bool:
        """Migrate a single resource with validation and retry logic"""
        resource_type = resource.get("resourceType")
        resource_id = resource.get("id")
        
        if not resource_type or not resource_id:
            return False
        
        # Apply validation fixes
        self.fix_resource_validation_issues(resource)
        
        # Check if resource already exists in GCP
        try:
            check_resp = self.gcp_request(f"{resource_type}/{resource_id}")
            if check_resp.status_code == 200:
                print(f"[DEBUG] {resource_type}/{resource_id} already exists - skipping")
                return True
        except:
            pass  # Resource doesn't exist, proceed with migration
        
        # Attempt migration with retries
        for attempt in range(max_retries):
            try:
                upload_resp = self.gcp_request(f"{resource_type}/{resource_id}", 
                                             method="PUT", data=resource)
                
                if upload_resp.status_code in [200, 201]:
                    return True
                elif upload_resp.status_code == 400:
                    # Validation error - try to fix and retry
                    if attempt < max_retries - 1:
                        error_text = upload_resp.text
                        if self.fix_validation_error(resource, error_text):
                            continue
                    return False
                else:
                    if attempt == max_retries - 1:
                        print(f"[ERROR] Failed to upload {resource_type}/{resource_id}: {upload_resp.status_code}")
                        return False
                    time.sleep(2 ** attempt)  # Exponential backoff
                    
            except Exception as e:
                if attempt == max_retries - 1:
                    print(f"[ERROR] Exception uploading {resource_type}/{resource_id}: {e}")
                    return False
                time.sleep(2 ** attempt)
        
        return False

    def fix_resource_validation_issues(self, resource: dict):
        """Fix common FHIR validation issues"""
        resource_type = resource.get("resourceType", "")
        
        # Fix missing div in text elements
        if "text" in resource and isinstance(resource["text"], dict):
            text_elem = resource["text"]
            if "div" not in text_elem or not text_elem["div"]:
                resource_summary = f"{resource_type}/{resource.get('id', 'unknown')}"
                text_elem["div"] = f'<div xmlns="http://www.w3.org/1999/xhtml">{resource_summary}</div>'
                text_elem["status"] = text_elem.get("status", "generated")
                self.stats['validation_fixes_applied']['missing_div'] += 1
        
        # Fix broken contained references
        if "contained" in resource:
            contained_ids = {r.get("id") for r in resource["contained"] if isinstance(r, dict) and "id" in r}
            fixes = self.fix_contained_references_recursive(resource, contained_ids)
            if fixes > 0:
                self.stats['validation_fixes_applied']['broken_contained_refs'] += fixes
        
        # Remove invalid references
        fixes = self.clean_invalid_references_recursive(resource)
        if fixes > 0:
            self.stats['validation_fixes_applied']['invalid_references'] += fixes

    def fix_contained_references_recursive(self, obj, valid_contained_ids: set) -> int:
        """Fix contained references recursively"""
        fixes = 0
        
        if isinstance(obj, dict):
            for key, value in list(obj.items()):
                if key == "reference" and isinstance(value, str) and value.startswith("#"):
                    ref_id = value[1:]
                    if not ref_id or ref_id not in valid_contained_ids:
                        del obj[key]
                        fixes += 1
                elif isinstance(value, (dict, list)):
                    fixes += self.fix_contained_references_recursive(value, valid_contained_ids)
        elif isinstance(obj, list):
            for item in obj:
                fixes += self.fix_contained_references_recursive(item, valid_contained_ids)
        
        return fixes

    def clean_invalid_references_recursive(self, obj) -> int:
        """Clean invalid references recursively"""
        fixes = 0
        
        if isinstance(obj, dict):
            for key, value in list(obj.items()):
                if key == "reference" and isinstance(value, str):
                    if not value.strip() or value in ["#", "/", "NoReference"]:
                        del obj[key]
                        fixes += 1
                elif isinstance(value, (dict, list)):
                    fixes += self.clean_invalid_references_recursive(value)
        elif isinstance(obj, list):
            for item in obj:
                fixes += self.clean_invalid_references_recursive(item)
        
        return fixes

    def fix_validation_error(self, resource: dict, error_text: str) -> bool:
        """Attempt to fix specific validation errors based on GCP response"""
        resource_type = resource.get("resourceType")
        resource_id = resource.get("id")
        
        # Handle contained reference errors
        if "contained reference target doesn't exist" in error_text:
            import re
            ref_match = re.search(r"contained reference target doesn't exist: (#\S+)", error_text)
            if ref_match:
                problem_ref = ref_match.group(1)
                fixes = self.remove_specific_reference(resource, problem_ref)
                if fixes > 0:
                    print(f"[FIX] Removed problematic contained reference {problem_ref} from {resource_type}/{resource_id}")
                    self.stats['validation_fixes_applied']['emergency_contained_fix'] += fixes
                    return True
        
        # Handle missing div errors  
        elif "missing required field" in error_text and "div" in error_text:
            if "text" not in resource:
                resource["text"] = {
                    "status": "generated",
                    "div": f'<div xmlns="http://www.w3.org/1999/xhtml">Generated narrative for {resource_type}/{resource_id}</div>'
                }
                self.stats['validation_fixes_applied']['emergency_div_fix'] += 1
                return True
        
        return False

    def remove_specific_reference(self, obj, target_ref: str) -> int:
        """Remove a specific reference from a resource"""
        fixes = 0
        
        if isinstance(obj, dict):
            for key, value in list(obj.items()):
                if key == "reference" and value == target_ref:
                    del obj[key]
                    fixes += 1
                elif isinstance(value, (dict, list)):
                    fixes += self.remove_specific_reference(value, target_ref)
        elif isinstance(obj, list):
            for item in obj:
                fixes += self.remove_specific_reference(item, target_ref)
        
        return fixes

    # =============================================================================
    # Migration Orchestration
    # =============================================================================
    def run_full_migration(self):
        """Run complete migration based on Phase 2 migration plan"""
        print("🚀 Starting Full Azure to GCP FHIR Migration")
        print("=" * 60)
        
        self.stats['start_time'] = datetime.now()
        
        try:
            # Authentication
            self.get_azure_token()
            self.get_gcp_session()
            
            # Discover current resources (updated counts)
            print("\n🔍 Phase 1: Resource Discovery")
            current_counts = self.discover_all_resources()
            
            # Execute migration based on plan
            print(f"\n🎯 Phase 2: Executing Migration Plan - {self.migration_plan['recommended_approach']}")
            
            migration_groups = self.migration_plan.get('migration_groups', [])
            total_groups = len(migration_groups)
            
            for group_idx, group in enumerate(migration_groups, 1):
                print(f"\n{'='*60}")
                print(f"🔄 GROUP {group_idx}/{total_groups}: {group['group_name']}")
                print(f"Priority: {group['priority']} | Parallel: {group.get('parallel_processing', False)}")
                print(f"{'='*60}")
                
                group_resources = group.get('resources', [])
                batch_size = group.get('batch_size', 100)
                parallel_processing = group.get('parallel_processing', False)
                
                # Filter to resources that actually have data
                resources_to_migrate = [
                    r for r in group_resources 
                    if current_counts.get(r['resource_type'], 0) > 0
                ]
                
                if not resources_to_migrate:
                    print(f"[INFO] ⏭️ Skipping {group['group_name']} - no resources found")
                    continue
                
                print(f"[INFO] 📋 Migrating {len(resources_to_migrate)} resource types in this group")
                
                # Migrate each resource type in the group
                group_results = []
                
                for resource_info in resources_to_migrate:
                    resource_type = resource_info['resource_type']
                    
                    # Use batch size from migration plan or group default
                    resource_batch_size = self.migration_plan.get('batch_recommendations', {}).get(
                        resource_type, {}).get('batch_size', batch_size)
                    
                    # Determine thread count for parallel processing
                    thread_count = 4 if parallel_processing else 1
                    
                    # Migrate the resource type
                    progress = self.migrate_resource_type(
                        resource_type, 
                        batch_size=resource_batch_size,
                        parallel_threads=thread_count
                    )
                    
                    group_results.append(progress)
                    
                    # Brief pause between resource types
                    time.sleep(1)
                
                # Report group completion
                successful_types = len([r for r in group_results if r.status == "completed"])
                failed_types = len([r for r in group_results if r.status == "failed"])
                
                print(f"\n[INFO] 📊 {group['group_name']} Summary:")
                print(f"[INFO]   ✅ Successful: {successful_types} resource types")
                print(f"[INFO]   ❌ Failed: {failed_types} resource types")
                
                # Wait between groups for dependencies
                if group_idx < total_groups:
                    print(f"[INFO] ⏸️ Waiting 30 seconds before next group...")
                    time.sleep(30)
            
            # Final summary
            self.stats['end_time'] = datetime.now()
            self.generate_migration_summary()
            
        except Exception as e:
            print(f"[ERROR] ❌ Migration failed: {e}")
            raise

    def generate_migration_summary(self):
        """Generate comprehensive migration summary"""
        duration = (self.stats['end_time'] - self.stats['start_time']).total_seconds()
        overall_progress = self.progress_tracker.get_overall_progress()
        
        print(f"""
🎉 MIGRATION COMPLETE!
{'='*60}

⏱️ Duration: {duration/3600:.1f} hours ({duration:.0f} seconds)

📊 Overall Results:
  Resource Types: {overall_progress['completed_types']}/{overall_progress['total_types']} completed
  Total Resources: {overall_progress['migrated_resources']:,}/{overall_progress['total_resources']:,} migrated
  Success Rate: {(overall_progress['migrated_resources']/max(overall_progress['total_resources'],1))*100:.1f}%
  Failed Resources: {overall_progress['failed_resources']:,}

🔧 Validation Fixes Applied:
""")
        
        for fix_type, count in self.stats['validation_fixes_applied'].items():
            print(f"  {fix_type}: {count:,}")
        
        print(f"""
📁 Generated Files:
  ✅ migration_progress.db (detailed progress tracking)
  ✅ current_resource_discovery.json (final resource counts)
  
🔍 Next Steps:
  1. Run validation tools to verify migration completeness
  2. Perform reference integrity checks
  3. Conduct user acceptance testing
  4. Update applications to use GCP endpoints
""")

def main():
    parser = argparse.ArgumentParser(description="Enhanced FHIR Migration Script")
    parser.add_argument("--config", 
                       default="/home/bhagatsingh/shell_scriptsb/src/common_lib/configfile.ini",
                       help="Path to configuration file")
    parser.add_argument("--migration-plan", 
                       default="migration_plan.json",
                       help="Path to migration plan from Phase 2")
    parser.add_argument("--resource-type",
                       help="Migrate only specified resource type")
    parser.add_argument("--batch-size", type=int, default=100,
                       help="Batch size for migration")
    parser.add_argument("--parallel-threads", type=int, default=1,
                       help="Number of parallel threads")
    parser.add_argument("--discover-only", action="store_true",
                       help="Only discover resources, don't migrate")
    
    args = parser.parse_args()
    
    try:
        engine = EnhancedMigrationEngine(args.config, args.migration_plan)
        
        if args.discover_only:
            # Only run discovery
            engine.get_azure_token()
            resource_counts = engine.discover_all_resources()
            print(f"[INFO] 📊 Discovery complete. Found {sum(resource_counts.values()):,} total resources.")
            
        elif args.resource_type:
            # Migrate specific resource type
            engine.get_azure_token()
            engine.get_gcp_session()
            progress = engine.migrate_resource_type(
                args.resource_type, 
                batch_size=args.batch_size,
                parallel_threads=args.parallel_threads
            )
            print(f"[INFO] 📊 {args.resource_type} migration: {progress.status}")
            
        else:
            # Run full migration
            engine.run_full_migration()
        
    except FileNotFoundError as e:
        print(f"[ERROR] File not found: {e}")
        print("[ERROR] Ensure configuration file exists and Phase 2 planning is complete.")
    except Exception as e:
        print(f"[ERROR] Migration failed: {e}")
        raise

if __name__ == "__main__":
    main()
